"""Pre-write secret guard tests."""

from __future__ import annotations

import pytest

from compound_memory.storage import MemoryStore
from compound_memory.storage.validation import check_no_secrets, detect_secret_kind


def _md_paths(store: MemoryStore) -> list[str]:
    return sorted(p.relative_to(store.root).as_posix() for p in store.root.rglob("*.md"))


def _secret_samples() -> list[tuple[str, str]]:
    """Build secret samples at runtime to avoid static plaintext literals."""
    return [
        (
            "private-key",
            "-----BEGIN " + "PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSj",
        ),
        (
            "private-key",
            "-----BEGIN " + "RSA " + "PRIVATE KEY-----\nMIIEowIBAAKCAQEA",
        ),
        (
            "private-key",
            "-----BEGIN " + "OPENSSH " + "PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjE=",
        ),
        (
            "openai-anthropic-key",
            "openai=" + "sk-" + "proj" + "A1b2C3d4E5f6G7h8I9j0",
        ),
        (
            "openai-anthropic-key",
            "anthropic=" + "sk-" + "ant-" + "api03-" + "A1b2C3d4E5f6G7h8I9j0",
        ),
        (
            "github-token",
            "token " + "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4",
        ),
        (
            "github-token",
            "oauth " + "gho_" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6",
        ),
        (
            "github-token",
            "pat " + "github_" + "pat_" + "11ABCDEFG0123456789_abcdef",
        ),
        (
            "aws-access-key",
            "aws_access_key_id=" + "AKIA" + "IOSFODNN7EXAMPLE",
        ),
        (
            "slack-token",
            "slack=" + "xoxb-" + "123456789012-" + "abcdefghijklmno",
        ),
        (
            "slack-token",
            "slack_user=" + "xoxp-" + "123456789012-" + "zyxwvutsrqponml",
        ),
        (
            "google-api-key",
            "gkey=" + "AIza" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q",
        ),
        (
            "database-uri-credentials",
            "postgres" + "://app:" + "Tr0ub4dor99" + "@prod.db.internal:5432/app",
        ),
        (
            "database-uri-credentials",
            "postgresql" + "://admin:" + "S3cur3P4ss!" + "@10.0.0.5:5432/main",
        ),
        (
            "database-uri-credentials",
            "mysql" + "://root:" + "MySql99Pass" + "@db.internal:3306/orders",
        ),
        (
            "database-uri-credentials",
            "mongodb" + "://svc:" + "M0ng0S3cr3t" + "@mongo.internal:27017/logs",
        ),
        (
            "database-uri-credentials",
            "redis" + "://default:" + "R3d1sAuth88" + "@cache.internal:6379/0",
        ),
        (
            "database-uri-credentials",
            "amqp" + "://worker:" + "R4bb1tMq77" + "@mq.internal:5672/vhost",
        ),
    ]


def _extract_raw_secret(kind: str, sample: str) -> str:
    if kind == "private-key":
        return sample.splitlines()[0]
    if kind == "database-uri-credentials":
        return sample.split("://", 1)[1].split("@", 1)[0].split(":", 1)[1]
    return sample.split("=", 1)[-1].split(" ", 1)[-1]


class TestSecretGuardDetection:
    @pytest.mark.parametrize(("expected_kind", "sample"), _secret_samples())
    def test_detect_and_check_reject_all_seven_categories(
        self, expected_kind: str, sample: str
    ) -> None:
        assert detect_secret_kind(sample) == expected_kind
        raw = _extract_raw_secret(expected_kind, sample)
        with pytest.raises(ValueError) as exc_info:
            check_no_secrets(sample)
        msg = str(exc_info.value)
        assert expected_kind in msg
        assert raw not in msg

    def test_placeholder_uri_followed_by_real_uri_is_rejected(self) -> None:
        real_pw = "Pr0d" + "P4ss99"
        content = (
            "dev: postgres://user:password@localhost:5432/dev\n"
            + "prod: "
            + "postgres"
            + "://app:"
            + real_pw
            + "@prod.db:5432/prod"
        )
        assert detect_secret_kind(content) == "database-uri-credentials"
        with pytest.raises(ValueError) as exc_info:
            check_no_secrets(content)
        msg = str(exc_info.value)
        assert "database-uri-credentials" in msg
        assert real_pw not in msg


class TestSecretGuardWritePaths:
    @pytest.mark.parametrize(("expected_kind", "sample"), _secret_samples())
    def test_store_write_blocks_before_disk_and_git(
        self, store: MemoryStore, expected_kind: str, sample: str
    ) -> None:
        before_files = _md_paths(store)
        before_commits = len(store.git_log(50))
        raw = _extract_raw_secret(expected_kind, sample)

        with pytest.raises(ValueError) as exc_info:
            store.write(sample, type="fact", source="agent-a")

        msg = str(exc_info.value)
        assert expected_kind in msg
        assert raw not in msg
        assert _md_paths(store) == before_files
        assert len(store.git_log(50)) == before_commits

    def test_batch_write_blocks_secret_before_disk_and_git(self, store: MemoryStore) -> None:
        before_files = _md_paths(store)
        before_commits = len(store.git_log(50))
        token = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4"

        with pytest.raises(ValueError) as exc_info:
            with store.batch():
                store.write(f"leaked {token}", type="fact", source="agent-a")

        msg = str(exc_info.value)
        assert "github-token" in msg
        assert token not in msg
        assert _md_paths(store) == before_files
        assert len(store.git_log(50)) == before_commits

    def test_distill_apply_blocks_secret_before_disk(self, store: MemoryStore) -> None:
        src = store.write("safe episode note", type="episode", source="agent-a")
        before_files = _md_paths(store)
        before_commits = len(store.git_log(50))
        key = "AKIA" + "IOSFODNN7EXAMPLE"

        with pytest.raises(ValueError) as exc_info:
            store.distill_apply(
                f"distilled {key}",
                type="insight",
                source="agent-a",
                source_ids=[src["id"]],
            )

        msg = str(exc_info.value)
        assert "aws-access-key" in msg
        assert key not in msg
        assert _md_paths(store) == before_files
        assert len(store.git_log(50)) == before_commits


class TestSecretGuardNoFalsePositives:
    @pytest.mark.parametrize(
        "safe_content",
        [
            "不要在代码里硬编码 API key 或 JWT token",
            "密码策略要求 12 位",
            "postgres://user:password@localhost:5432/app",
            "redis://default:<password>@127.0.0.1:6379",
            "mysql://root:changeme@db/test",
            "mongodb://admin:${DB_PASS}@db.local:27017/app",
            "amqp://guest:******@mq.local:5672/",
            "sk-short",
            "已脱敏凭证 [REDACTED] 不会触发拦截",
        ],
    )
    def test_normal_technical_memories_pass(
        self, store: MemoryStore, safe_content: str
    ) -> None:
        assert detect_secret_kind(safe_content) is None
        check_no_secrets(safe_content)
        result = store.write(safe_content, type="fact", source="agent-a")
        assert result["id"]
