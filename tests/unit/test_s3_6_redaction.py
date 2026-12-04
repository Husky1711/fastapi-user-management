"""Step 3, section 3.6: password hashes never survive redaction (review round 10, M1)."""

import pytest

from app.core.redaction import redact

HASH = "$argon2id$v=19$m=65536,t=3,p=4$7Eqe+ab/cQ$c0T1tszNOZ1bBrxW6YUXBogUlcSdksBVsVI7jVFAOj8"


@pytest.mark.parametrize(
    "text",
    [
        f"[parameters: ('{HASH}', -1, UUID('0b0c'))]",
        f"stored={HASH} next",
        HASH.replace("argon2id", "argon2i"),
    ],
)
def test_s3_6_26_an_argon2_hash_is_masked_wherever_it_appears(text: str) -> None:
    cleaned = redact(text)
    assert "c0T1tsz" not in cleaned
    assert "7Eqe" not in cleaned
    assert "$argon2" in cleaned  # the kind stays visible: "$argon2id$***"
