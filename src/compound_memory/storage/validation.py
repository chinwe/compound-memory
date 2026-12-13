"""校验与门禁谓词（机制件，#36 片 f）：ns/key/validity 校验、身份裁决。

单一定义点：门禁谓词的定义全部收在本模块；执行时序不动——参数型动词
（write/search 的 ns 校验）在方法入口、按 id 动词（feedback/revive/get）
在锁内 find 之后（ns 只有 find 后才知道），调用点留在 facade 的动词
方法内（ADR 0003 裁决 5：「门禁不散进动词模块」指谓词定义单点）。
"""

from __future__ import annotations

import datetime as dt
import math
import re
from collections.abc import Collection

from ..model import LESSON_ROLES, MEMORY_TYPES

# ns / mem_id 的路径组件白名单：两者都被直接拼进存储路径或 rglob 模式，
# 来自 LLM/宿主输出，格式不设防时 ns='agent-../../x' 可写出存储根、
# mem_id='*' 可经 rglob 命中库内任意记忆（2026-10-05 审计 P1-1/P2-3）。
# 合法 id（新写 YYYYMMDD_ + uuid4 hex32，存量 YYYYMMDD_hex6 仍可读）
# 与现有全部 ns 取值均落在 [A-Za-z0-9_-] 内。读取不收紧到 32 hex。
_PATH_COMPONENT_RE = re.compile(r"^[A-Za-z0-9_-]+$")

# key 是 key_conflicts 类型（fact/insight/skill/decision）同 key 更新的稳定锚点，
# 格式约束在落库单点（_write_new，write/batch/distill-apply 共用）：小写字母数字段
# 以短横线连接。原为纯文档约定、
# write 无校验，2026-10-05 单日多会话沉淀出成批日期前缀 key——日期化 key 天然
# 一次性（id 已含日期），等于放弃同 key 更新通道。日期前缀的取舍归文档，这里只守字符集与结构。
_KEY_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")

# 单条正文上限（#60）：词法缓存按 token 频表落盘，无上限的 payload 会把
# tokens.json 与 git 历史撑爆。256 Ki 字符够一条长 episode，挡掉整文件倾倒。
MAX_CONTENT_CHARS = 262_144

# 未注入进程身份时的固定告警文案（stats / doctor / server 启动共用，勿另写一份）。
# CLI 健康面以此为硬失败（退出码 1）；MCP 工具不因此中断，只打这行启动日志。
ATTESTATION_WARNING = (
    "COMPOUND_MEMORY_AGENT_ID is unset; caller identity is self-reported and can be forged. "
    "Set a stable agent id in the host MCP env before sharing _shared across agents. "
    "CLI stats and doctor exit 1 until it is set; MCP tools keep running."
)


def check_confidence(confidence: object) -> None:
    """confidence 落库门（write_new 单点，write / batch / distill_apply 共用，#110）。

    None = 未携带，放行（调用方缺省 0.5）。bool 是 int 的子类，True/False
    会混过 1/0，必须先拒绝。非 int/float、非有限值（nan/inf）以及 [0, 1]
    之外都是调用方错误：ValueError，且必须发生在落盘之前。MCP memory_write
    不接收该参数；CLI distill-apply 与库内写入都落到这一处。
    """
    if confidence is None:
        return
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise ValueError(f"confidence must be a finite number in [0, 1], got: {confidence!r}")
    # bool 已排除；此处 confidence 是 int | float，isfinite 与区间比较才有类型。
    if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
        raise ValueError(f"confidence must be a finite number in [0, 1], got: {confidence!r}")


def check_content_size(content: str) -> None:
    """正文体积门（write_new 单点，write/batch/distill 共用）。

    超限是调用方错误：ValueError，且必须发生在落盘之前。"""
    if len(content) > MAX_CONTENT_CHARS:
        raise ValueError(
            f"content exceeds {MAX_CONTENT_CHARS} characters ({len(content)}); "
            "split it or store a short pointer instead of the full payload"
        )

# High-confidence credential patterns checked before persistence.
SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("openai-anthropic-key", re.compile(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{20,}")),
    (
        "github-token",
        re.compile(r"(?<![A-Za-z0-9_])(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}"),
    ),
    ("aws-access-key", re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}(?![A-Za-z0-9])")),
    ("slack-token", re.compile(r"(?<![A-Za-z0-9_-])xox[baprs]-[A-Za-z0-9-]{16,}")),
    ("google-api-key", re.compile(r"(?<![A-Za-z0-9_-])AIza[0-9A-Za-z_-]{35}(?![A-Za-z0-9_-])")),
    (
        "database-uri-credentials",
        re.compile(
            r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|rediss?|amqps?)://[^\s:/@]+:([^\s/@]{6,})@[^\s/]+"
        ),
    ),
)

_PLACEHOLDER_PASSWORDS: frozenset[str] = frozenset(
    {
        "pass",
        "password",
        "passwd",
        "secret",
        "changeme",
        "change_me",
        "example",
        "placeholder",
        "your_password",
        "your-password",
        "redacted",
        "dummy",
        "testpass",
        "replace_me",
    }
)


def _is_placeholder_password(password: str) -> bool:
    lower = password.strip().lower()
    if lower in _PLACEHOLDER_PASSWORDS:
        return True
    if ("<" in lower and ">" in lower) or ("${" in lower and "}" in lower):
        return True
    if "***" in lower or (lower.startswith("[") and lower.endswith("]")):
        return True
    if set(lower) <= {"*", "x"}:
        return True
    return lower.startswith(("your_", "your-", "example_", "example-"))


def detect_secret_kind(content: str) -> str | None:
    """Return the first matched secret category name, or None if clean."""
    for kind, pattern in SECRET_RULES:
        if kind == "database-uri-credentials":
            for match in pattern.finditer(content):
                if not _is_placeholder_password(match.group(1)):
                    return kind
        elif pattern.search(content):
            return kind
    return None


def check_no_secrets(content: str) -> None:
    """Reject content containing high-confidence credentials before persistence."""
    kind = detect_secret_kind(content)
    if kind is not None:
        raise ValueError(
            f"content rejected: potential secret detected ({kind}); "
            "remove or redact credentials before writing to memory"
        )


def normalize_agent_id(raw: str | None) -> str | None:
    """环境变量里的进程身份：未设置、空串、纯空白都视为未注入。

    store 不读环境变量。CLI 与 MCP server 在传入 MemoryStore 之前调用，
    与 COMPOUND_MEMORY_PROJECT 的 adapter 读法同型。"""
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped or None


def attestation_status(agent_id: str | None) -> dict[str, str | bool | None]:
    """进程身份是否经 COMPOUND_MEMORY_AGENT_ID 注入（#57）。

    未注入不拒绝库读写与 MCP 工具（单机会话仍可用），但 warning 必须出现在
    stats 里——多 Agent 共享 _shared 时自报身份可被伪造。空白归一在 CLI / server
    adapter（normalize_agent_id），不在这里。CLI `stats` / `doctor` 把未注入
    翻译成退出码 1；那是健康检查，不是存储层拒绝。"""
    if agent_id:
        return {"attested": True, "agent_id": agent_id, "warning": None}
    return {"attested": False, "agent_id": None, "warning": ATTESTATION_WARNING}


def check_validity(valid_from: str | None, valid_until: str | None) -> None:
    """有效期字段校验（write 单点）：ISO date 格式 + from<=until，坏输入响亮抛 ValueError。"""
    for name, value in (("valid_from", valid_from), ("valid_until", valid_until)):
        if value is None:
            continue
        try:
            dt.date.fromisoformat(value)
        except (ValueError, TypeError):
            raise ValueError(f"{name} must be an ISO date (YYYY-MM-DD), got: {value!r}")
    if valid_from and valid_until and dt.date.fromisoformat(valid_from) > dt.date.fromisoformat(valid_until):
        raise ValueError(f"valid_from {valid_from!r} is after valid_until {valid_until!r}")


def check_key(key: str | None) -> None:
    """key 格式校验（落库单点调用，write/batch/distill-apply 共用；None = 未携带，放行）。

    原 _write_new 内联校验上收至此（#36 片 f）：报错文案与时机逐位不变。"""
    if key and not _KEY_RE.match(key):
        raise ValueError(
            f"key must match {_KEY_RE.pattern} (lowercase alphanumeric segments joined by dashes), got: {key!r}"
        )


def check_lesson_role(lesson_role: str | None) -> None:
    """lesson_role 校验（write 落库与 frontmatter parse 共用，#78）。

    None = 未标注（普通记忆）。只允许 lesson / avoid；空串与其它值都是
    调用方错误。扫描器只认这个字段，不认 key 前缀。
    """
    if lesson_role is None:
        return
    if lesson_role not in LESSON_ROLES:
        raise ValueError(
            f"lesson_role must be one of {LESSON_ROLES} or omitted, got: {lesson_role!r}"
        )


def check_search_types(types: Collection[str] | str | None) -> frozenset[str] | None:
    """search types 过滤器校验与归一化：接受单个 str 或非空 Collection[str]。"""
    if types is None:
        return None
    items = (types,) if isinstance(types, str) else tuple(types)
    if not items:
        raise ValueError(
            f"types must be non-empty and contain only {MEMORY_TYPES}, got: {types!r}"
        )
    for item in items:
        if item not in MEMORY_TYPES:
            raise ValueError(f"type must be one of {MEMORY_TYPES}, got: {item!r}")
    return frozenset(items)


def check_project(project: str | None) -> None:
    """project slug 校验（ADR 0010）：复用 key 格式正则（小写字母数字段以短横线
    连接），写侧落库单点与检索侧入口共用本谓词；None = 未标注（全局），放行。
    空串不等价于「未携带」——落库会成为对所有读方都不可见的幽灵字段，响亮拒绝。"""
    if project is None:
        return
    if not _KEY_RE.match(project):
        raise ValueError(
            f"project must match {_KEY_RE.pattern} (lowercase alphanumeric segments joined by dashes), got: {project!r}"
        )


def check_ns(ns: str) -> None:
    """ns 格式校验（write/search 共用）：非法 ns 是调用方错误，必须抛错——
    search 侧静默返回空结果会让 agent 误判"无相关记忆"。

    字符集白名单先行于前缀检查：ns 直接拼进存储路径（active_path），
    "agent-../../x" 曾可把 .md 写出存储根（2026-10-05 审计 P1-1）——
    白名单同时封死穿越、glob 元字符与路径分隔，且必须在越权检查之前
    （恶意 ns 自证身份的 owner 校验没有资格先跑）。
    """
    if not _PATH_COMPONENT_RE.match(ns):
        raise ValueError(f"ns contains characters outside [A-Za-z0-9_-]: {ns!r}")
    if ns != "_shared" and not ns.startswith("agent-"):
        raise ValueError("ns must be '_shared' or start with 'agent-'")


def check_ns_owner(ns: str, identity: str | None, role: str = "reader") -> None:
    """读/反馈侧 owner 校验：agent-* 私有 ns 只有属主宿主可读、可反馈。

    与 write 的 `check_ns + PermissionError` 对称——写侧已保证非属主写不进
    私有 ns，读侧若不校验则任何宿主显式传 ns=agent-<别人> 即可越权读全量
    （2026-10-03 实测：search 签名原本无调用方身份参数，跨宿主零阻力）；
    feedback 侧不校验则外来 agent 可刷 uses/confidence 或复活归档。

    identity 缺省时对 _shared 放行、对 agent-* 拒绝：宁可不读，不猜身份。
    role 只是让报错指引对得上调用方的参数名（reader / agent）。
    """
    if not ns.startswith("agent-"):
        return
    owner = ns[len("agent-"):]
    if identity in (ns, owner):
        return
    raise PermissionError(
        f"namespace {ns!r} is private to {owner!r}; {role} is {identity!r}. "
        f"Pass {role}={ns!r} or {role}={owner!r} if you are that host."
    )


def resolve_identity(value: str | None, role: str, agent_id: str | None) -> str | None:
    """身份裁决：进程注入（agent_id）优先于调用方自报。

    - 未启用 attestation（agent_id 为空）⇒ 原样放行，行为同旧版（自报身份）。
    - 调用方缺省 ⇒ 自动补进程身份（诚实缺省，如 search 私有 ns 忘带 reader）。
    - 调用方与进程身份等价（agent-x / x 两种形式）⇒ 归一化为 agent_id，
      保证 validated_by 等记录字段去重一致。
    - 调用方与进程身份矛盾 ⇒ 响亮报错（伪造/配错宿主都该炸，不该静默改写）。
    """
    if agent_id is None:
        return value
    if value is None:
        return agent_id
    accepted = {agent_id, agent_id.removeprefix("agent-")}
    if value in accepted:
        return agent_id
    raise PermissionError(
        f"{role} {value!r} contradicts attested agent {agent_id!r} "
        f"(COMPOUND_MEMORY_AGENT_ID); the process identity wins"
    )
