# -*- coding: utf-8 -*-
"""短信验证码通道（可插拔）。

设计原则：
- 明文凭据（允许找回的手机号、WorkBuddy OTP publishable key）只从加密凭据库读取，
  不硬编码、不落本项目文件、不打印、不回显。
- 复用学科打卡小程序已验证的 WorkBuddy 云服务 OTP 接口（sendOtp / verifyOtp）。
  接口与鉴权见 subject-checkin 项目：
    POST {endpoint}/.cloud/auth/v1/verification            body: {phone_number, target:'ANY'}
    POST {endpoint}/.cloud/auth/v1/verification/verify     body: {verification_id, verification_code}
    header: x-wb-webapp-access-key: <publishableKey>
- 未配置 publishable key 时自动降级到「调试模式」：验证码写到本地日志与内存，
  仅用于本机自测；页面会明确标注。调试模式永远不能用于公网。

凭据库键（由用户自行写入）：
  recovery_phone          允许找回的手机号（唯一白名单）
  wb_otp_publishable_key  WorkBuddy 云服务 OTP 的 publishableKey（wbpk_ 开头）
可选：
  wb_otp_endpoint         默认 https://mp-api.app.workbuddy.host
"""
import os
import sys
import json
import time
import secrets
import threading
import urllib.request
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(HERE)
SECRET_TOOL = os.path.join(PROJECT_ROOT, "tools", "get_secret.py")
DEFAULT_ENDPOINT = "https://mp-api.app.workbuddy.host"

_OTP_PATH = "/.cloud/auth/v1/verification"
_VERIFY_PATH = "/.cloud/auth/v1/verification/verify"
_KEY_HEADER = "x-wb-webapp-access-key"

# 调试模式下的验证码存储：phone -> {code, expires_at}
_debug_codes = {}
_lock = threading.Lock()
DEBUG_LOG = os.path.join(HERE, "cache", "sms_debug.log")


def _secret(key, default=""):
    """从加密凭据库读一个键；读不到返回 default。绝不打印明文。"""
    try:
        import subprocess
        p = subprocess.run([sys.executable, SECRET_TOOL, "get", key],
                           capture_output=True, text=True)
        if p.returncode != 0:
            return default
        return (p.stdout or "").strip() or default
    except Exception:
        return default


def subprocess_output(cmd):
    import subprocess
    return subprocess.check_output(cmd, text=True)


def allowed_phone():
    """返回允许找回的手机号白名单（单一号码）。未配置返回空串。"""
    return _secret("recovery_phone", "")


def is_configured():
    """是否配置了真实短信通道（publishable key）。"""
    return bool(_secret("wb_otp_publishable_key", ""))


def _endpoint():
    return _secret("wb_otp_endpoint", DEFAULT_ENDPOINT).rstrip("/")


def _post(path, body, timeout=20):
    """向 WorkBuddy 云服务发一个 JSON POST，返回 (data, error)。"""
    key = _secret("wb_otp_publishable_key", "")
    if not key:
        return None, "短信通道未配置"
    url = _endpoint() + path
    payload = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload, method="POST",
        headers={_KEY_HEADER: key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "ignore")
            return json.loads(raw or "{}"), None
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "ignore")
        msg = "短信服务返回 %s" % e.code
        try:
            obj = json.loads(raw)
            msg = obj.get("message") or obj.get("error") or msg
        except Exception:
            pass
        return None, msg
    except Exception as e:
        return None, "短信服务不可用: %s" % type(e).__name__


def send_code(phone):
    """发验证码。返回 (verification_id, debug_code_or_None, error)。"""
    if not phone:
        return None, None, "手机号不能为空"
    if is_configured():
        data, err = _post(_OTP_PATH, {"phone_number": phone, "target": "ANY"})
        if err:
            return None, None, err
        vid = (data or {}).get("verification_id")
        if not vid:
            return None, None, "短信服务未返回 verification_id"
        return vid, None, None
    # 调试模式：生成 6 位验证码，5 分钟有效，仅写本地日志
    code = "%06d" % secrets.randbelow(1000000)
    with _lock:
        _debug_codes[phone] = {"code": code, "expires_at": time.time() + 300}
    try:
        os.makedirs(os.path.dirname(DEBUG_LOG), exist_ok=True)
        with open(DEBUG_LOG, "a", encoding="utf-8") as f:
            f.write("%s DEBUG code for %s: %s\n" %
                    (time.strftime("%Y-%m-%d %H:%M:%S"), _mask(phone), code))
    except Exception:
        pass
    return "debug:" + phone, code, None


def verify_code(phone, verification_id, code):
    """校验验证码。返回 (ok, error)。"""
    if not phone or not code:
        return False, "参数不完整"
    if verification_id and verification_id.startswith("debug:"):
        with _lock:
            rec = _debug_codes.get(phone)
        if not rec or rec["expires_at"] < time.time():
            return False, "验证码已过期，请重新获取"
        if not secrets.compare_digest(str(rec["code"]), str(code).strip()):
            return False, "验证码不正确"
        with _lock:
            _debug_codes.pop(phone, None)
        return True, None
    data, err = _post(_VERIFY_PATH,
                      {"verification_id": verification_id, "verification_code": code})
    if err:
        return False, err
    # verify 成功会返回 verification_token；这里只确认接口未报错
    return True, None


def _mask(phone):
    if not phone or len(phone) < 7:
        return "***"
    return phone[:3] + "****" + phone[-4:]
