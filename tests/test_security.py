"""密码哈希、密钥掩码、登录限速、跳转地址校验。"""

from app.security import LoginLimiter, hash_password, mask_secret, safe_next, verify_password


def test_password_hash_roundtrip():
    hashed = hash_password("correct horse")
    assert hashed != "correct horse"
    assert verify_password(hashed, "correct horse")
    assert not verify_password(hashed, "wrong")
    assert not verify_password("", "anything")
    assert not verify_password("not-a-hash", "anything")


def test_mask_secret():
    assert mask_secret("sk-1234567890abcd") == "sk-...abcd"
    assert mask_secret("short") == "****"
    assert mask_secret("") == ""
    assert mask_secret(None) == ""
    # 掩码里不能包含中间部分
    assert "567890" not in mask_secret("sk-1234567890abcd")


def test_safe_next_only_allows_local_paths():
    assert safe_next("/diary?date=2026-10-26") == "/diary?date=2026-10-26"
    assert safe_next("//evil.example") == "/"
    assert safe_next("https://evil.example") == "/"
    assert safe_next("/\\evil.example") == "/"
    assert safe_next(None) == "/"


def test_login_limiter_locks_after_five_failures():
    limiter = LoginLimiter()
    for _ in range(4):
        limiter.record_failure("1.2.3.4")
    assert limiter.locked_for("1.2.3.4") == 0
    limiter.record_failure("1.2.3.4")
    assert limiter.locked_for("1.2.3.4") > 0
    assert limiter.locked_for("5.6.7.8") == 0  # 不影响其他来源
    limiter.reset("1.2.3.4")
    assert limiter.locked_for("1.2.3.4") == 0
