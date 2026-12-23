------------------------------ MODULE ConfidenceEvidence ------------------------------
\* sync_commit: 2a30fa1683074bb821186b9da356b8a3db27b7e1
\*
\* Compounding-engine confidence, ADR-0012 same-host gross cap, and ADR-0007
\* contradiction freeze / uphold state machine.
\*
\* All confidence values are scaled to integer thousandths so arithmetic matches
\* Python round(..., 3) with zero floating-point drift:
\*   500  = initial confidence (0.5)
\*   50   = CONF_FLOOR (0.05)          lifecycle.py:54
\*   1000 = confidence ceiling (1.0)   lifecycle.py:146
\*   100  = CONF_USE_BUMP (0.1)        lifecycle.py:51
\*   150  = CONF_CROSS_AGENT_BUMP (0.15) lifecycle.py:52
\*   200  = CONF_FAILURE_PENALTY (0.2) lifecycle.py:53
\*   300  = CONF_HOST_BUMP_CAP (0.3)   lifecycle.py:55
\*
\* Code each action stands for (one action = one write-locked store call):
\*   FeedbackSuccess(h)        lifecycle.py:155-221 feedback(..., outcome="success")
\*                             with fold_success (lifecycle.py:140-146),
\*                             host_bumps cap (lifecycle.py:206-212),
\*                             and resolve_identity (validation.py:270-289)
\*   FeedbackFailure(h)        lifecycle.py:155-221 feedback(..., outcome="failure")
\*                             with fold_failure (lifecycle.py:114-123) or
\*                             frozen _bump_failure_count (lifecycle.py:193-196)
\*   FeedbackContradiction(h)  lifecycle.py:197-199 feedback(..., outcome="contradiction")
\*                             appending a contradiction row (review_queue.py:77-84)
\*   FeedbackObsolete(h)       lifecycle.py:173-181 feedback(..., outcome="obsolete")
\*                             unconditionally archiving with no confidence change
\*   FeedbackUnknown(h)        lifecycle.py:182-218 feedback(..., outcome="unknown")
\*                             reviving if archived, recording event, zero numeric change
\*   ResolveUphold             review.py:120-132 review_resolve(ids=[id], uphold=True)
\*                             clearing all pending contradiction rows for this id
\*                             and applying fold_failure once without archiving
\*   ResolveArchive            review.py:134-143 review_resolve(ids=[id], uphold=False)
\*                             clearing pending contradiction rows and archiving memory
\*   Revive                    lifecycle.py:252-261 revive(mem_id)
\*   Stop                      terminal stutter toggle once steps = MaxSteps
\*
\* Broken switches (both FALSE in ConfidenceEvidence.cfg):
\*   AllowQuotaRefund = TRUE   models a net-quota regression where failure refunds
\*                             host_bumps[h], letting one host re-earn > 0.3 base.
\*   SkipFreezeGuard  = TRUE   models dropping `if not frozen:` (lifecycle.py:201),
\*                             letting feedback mutate confidence while contradicted.

EXTENDS Integers

CONSTANTS MaxSteps, AllowQuotaRefund, SkipFreezeGuard

VARIABLES
  conf,
  hostBumps,
  grossGranted,
  validatedBy,
  pendingContradictions,
  archived,
  uses,
  steps,
  lastAction,
  lastFrozen,
  lastConfDelta,
  lastHostBumpDelta,
  phase

Hosts == {"author", "peer"}

vars == <<
  conf, hostBumps, grossGranted, validatedBy, pendingContradictions,
  archived, uses, steps, lastAction, lastFrozen, lastConfDelta,
  lastHostBumpDelta, phase
>>

ClampUp(v) == IF v > 1000 THEN 1000 ELSE v
ClampDown(v) == IF v < 50 THEN 50 ELSE v

Init ==
  /\ conf = 500
  /\ hostBumps = [h \in Hosts |-> 0]
  /\ grossGranted = [h \in Hosts |-> 0]
  /\ validatedBy = {}
  /\ pendingContradictions = 0
  /\ archived = FALSE
  /\ uses = 0
  /\ steps = 0
  /\ lastAction = "init"
  /\ lastFrozen = FALSE
  /\ lastConfDelta = 0
  /\ lastHostBumpDelta = 0
  /\ phase = FALSE

FeedbackSuccess(h) ==
  /\ steps < MaxSteps
  /\ LET frozen == pendingContradictions > 0
         applyNumeric == (~frozen) \/ SkipFreezeGuard
         newValidator == (h \notin validatedBy) /\ (h # "author")
         canBaseBump == hostBumps[h] + 100 <= 300
         baseDelta == IF applyNumeric /\ canBaseBump THEN 100 ELSE 0
         crossDelta == IF applyNumeric /\ newValidator THEN 150 ELSE 0
         nextConf == ClampUp(conf + baseDelta + crossDelta)
     IN
       /\ archived' = FALSE
       /\ uses' = uses + 1
       /\ validatedBy' = validatedBy \cup {h}
       /\ hostBumps' = [hostBumps EXCEPT ![h] = @ + baseDelta]
       /\ grossGranted' = [grossGranted EXCEPT ![h] = @ + baseDelta]
       /\ conf' = nextConf
       /\ steps' = steps + 1
       /\ lastAction' = "fb_success"
       /\ lastFrozen' = frozen
       /\ lastConfDelta' = nextConf - conf
       /\ lastHostBumpDelta' = baseDelta
       /\ UNCHANGED <<pendingContradictions, phase>>

FeedbackFailure(h) ==
  /\ steps < MaxSteps
  /\ LET frozen == pendingContradictions > 0
         applyNumeric == (~frozen) \/ SkipFreezeGuard
         nextConf == IF applyNumeric THEN ClampDown(conf - 200) ELSE conf
         refund == IF AllowQuotaRefund /\ applyNumeric /\ hostBumps[h] >= 100 THEN 100 ELSE 0
     IN
       /\ archived' = FALSE
       /\ uses' = uses + 1
       /\ conf' = nextConf
       /\ hostBumps' = [hostBumps EXCEPT ![h] = @ - refund]
       /\ steps' = steps + 1
       /\ lastAction' = "fb_failure"
       /\ lastFrozen' = frozen
       /\ lastConfDelta' = nextConf - conf
       /\ lastHostBumpDelta' = -refund
       /\ UNCHANGED <<grossGranted, validatedBy, pendingContradictions, phase>>

FeedbackContradiction(h) ==
  /\ steps < MaxSteps
  /\ LET frozen == pendingContradictions > 0
     IN
       /\ archived' = FALSE
       /\ uses' = uses + 1
       /\ pendingContradictions' = pendingContradictions + 1
       /\ steps' = steps + 1
       /\ lastAction' = "fb_contradiction"
       /\ lastFrozen' = frozen
       /\ lastConfDelta' = 0
       /\ lastHostBumpDelta' = 0
       /\ UNCHANGED <<conf, hostBumps, grossGranted, validatedBy, phase>>

FeedbackObsolete(h) ==
  /\ steps < MaxSteps
  /\ LET frozen == pendingContradictions > 0
     IN
       /\ archived' = TRUE
       /\ uses' = uses + 1
       /\ steps' = steps + 1
       /\ lastAction' = "fb_obsolete"
       /\ lastFrozen' = frozen
       /\ lastConfDelta' = 0
       /\ lastHostBumpDelta' = 0
       /\ UNCHANGED <<conf, hostBumps, grossGranted, validatedBy, pendingContradictions, phase>>

FeedbackUnknown(h) ==
  /\ steps < MaxSteps
  /\ LET frozen == pendingContradictions > 0
     IN
       /\ archived' = FALSE
       /\ uses' = uses + 1
       /\ steps' = steps + 1
       /\ lastAction' = "fb_unknown"
       /\ lastFrozen' = frozen
       /\ lastConfDelta' = 0
       /\ lastHostBumpDelta' = 0
       /\ UNCHANGED <<conf, hostBumps, grossGranted, validatedBy, pendingContradictions, phase>>

ResolveUphold ==
  /\ steps < MaxSteps
  /\ pendingContradictions > 0
  /\ LET nextConf == ClampDown(conf - 200)
     IN
       /\ pendingContradictions' = 0
       /\ conf' = nextConf
       /\ steps' = steps + 1
       /\ lastAction' = "resolve_uphold"
       /\ lastFrozen' = TRUE
       /\ lastConfDelta' = nextConf - conf
       /\ lastHostBumpDelta' = 0
       /\ UNCHANGED <<hostBumps, grossGranted, validatedBy, archived, uses, phase>>

ResolveArchive ==
  /\ steps < MaxSteps
  /\ pendingContradictions > 0
  /\ pendingContradictions' = 0
  /\ archived' = TRUE
  /\ steps' = steps + 1
  /\ lastAction' = "resolve_archive"
  /\ lastFrozen' = TRUE
  /\ lastConfDelta' = 0
  /\ lastHostBumpDelta' = 0
  /\ UNCHANGED <<conf, hostBumps, grossGranted, validatedBy, uses, phase>>

Revive ==
  /\ steps < MaxSteps
  /\ archived = TRUE
  /\ archived' = FALSE
  /\ steps' = steps + 1
  /\ lastAction' = "revive"
  /\ lastFrozen' = (pendingContradictions > 0)
  /\ lastConfDelta' = 0
  /\ lastHostBumpDelta' = 0
  /\ UNCHANGED <<conf, hostBumps, grossGranted, validatedBy, pendingContradictions, uses, phase>>

Stop ==
  /\ steps = MaxSteps
  /\ phase' = ~phase
  /\ UNCHANGED <<
       conf, hostBumps, grossGranted, validatedBy, pendingContradictions,
       archived, uses, steps, lastAction, lastFrozen, lastConfDelta,
       lastHostBumpDelta
     >>

Next ==
  \/ \E h \in Hosts :
       \/ FeedbackSuccess(h)
       \/ FeedbackFailure(h)
       \/ FeedbackContradiction(h)
       \/ FeedbackObsolete(h)
       \/ FeedbackUnknown(h)
  \/ ResolveUphold
  \/ ResolveArchive
  \/ Revive
  \/ Stop

Spec == Init /\ [][Next]_vars

\* --- Invariants (ADR-0007 + ADR-0012) ---

ConfidenceBounded ==
  conf >= 50 /\ conf <= 1000

SingleHostGrossCap ==
  \A h \in Hosts :
    /\ hostBumps[h] >= 0
    /\ hostBumps[h] <= 300
    /\ grossGranted[h] <= 300

SingleHostCeiling ==
  (grossGranted["peer"] = 0 /\ "peer" \notin validatedBy) => conf <= 800

FreezeHoldsConfidence ==
  (lastAction \in {"fb_success", "fb_failure", "fb_contradiction", "fb_obsolete", "fb_unknown"} /\ lastFrozen)
    => (lastConfDelta = 0 /\ lastHostBumpDelta = 0)

ObsoleteAlwaysArchived ==
  (lastAction = "fb_obsolete") => (archived = TRUE /\ lastConfDelta = 0)

CrossHostBonusBounded ==
  conf <= 500 + grossGranted["author"] + grossGranted["peer"] + (IF "peer" \in validatedBy THEN 150 ELSE 0)

TypeOK ==
  /\ conf \in 50..1000
  /\ \A h \in Hosts : hostBumps[h] \in 0..300 /\ grossGranted[h] \in 0..(MaxSteps * 100)
  /\ validatedBy \subseteq Hosts
  /\ pendingContradictions \in 0..MaxSteps
  /\ archived \in BOOLEAN
  /\ uses \in 0..MaxSteps
  /\ steps \in 0..MaxSteps
  /\ lastAction \in {
       "init", "fb_success", "fb_failure", "fb_contradiction",
       "fb_obsolete", "fb_unknown", "resolve_uphold", "resolve_archive", "revive"
     }
  /\ lastFrozen \in BOOLEAN
  /\ lastConfDelta \in -1000..1000
  /\ lastHostBumpDelta \in -1000..1000
  /\ phase \in BOOLEAN

=============================================================================
