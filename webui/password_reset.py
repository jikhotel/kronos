# -*- coding: utf-8 -*-
"""手机验证码找回密码（独立蓝图，通用代码，可推远端）。

- 只允许凭据库中 recovery_phone 配置的唯一手机号（用户自填，不硬编码）。
- 仅用于重置内置 admin 账号；验证码校验走 sms_otp（WorkBuddy OTP / 调试模式）。
- 全程审计；限流：60 秒重发、单会话最多 5 次校验。
"""
import time
import secrets

from flask import Blueprint, render_template, request, jsonify, session

import sms_otp

bp = Blueprint("password_reset", __name__)

_RESEND_SECONDS = 60
_MAX_ATTEMPTS = 5


def _auth():
    import auth as kronos_auth
    return kronos_auth


def _admin_uid():
    for u in _auth().list_users():
        if u["username"] == "admin":
            return u["id"]
    return None


def _check_phone(phone):
    """手机号必须是凭据库配置的唯一白名单号。"""
    allowed = sms_otp.allowed_phone()
    return bool(allowed) and (phone or "").strip() == allowed


@bp.route("/forgot")
def forgot_page():
    return render_template("forgot.html",
                           debug_mode=not sms_otp.is_configured(),
                           configured=bool(sms_otp.allowed_phone()))


@bp.route("/api/forgot/send-code", methods=["POST"])
def send_code():
    data = request.get_json(silent=True) or {}
    phone = (data.get("phone") or "").strip()
    if not _check_phone(phone):
        # 不泄露白名单号码本身
        return jsonify({"error": "该手机号未绑定找回服务"}), 400
    now = time.time()
    last = session.get("_forgot_last_send", 0)
    if now - last < _RESEND_SECONDS:
        wait = int(_RESEND_SECONDS - (now - last)) + 1
        return jsonify({"error": "请 %d 秒后再试" % wait}), 429

    vid, debug_code, err = sms_otp.send_code(phone)
    if err:
        _auth().log_op(phone, "找回密码", "发码失败: %s" % err, 500)
        return jsonify({"error": err}), 500
    session["_forgot_vid"] = vid
    session["_forgot_phone"] = phone
    session["_forgot_last_send"] = now
    session["_forgot_attempts"] = 0
    _auth().log_op(phone, "找回密码", "验证码已发送%s" %
                   ("(调试模式)" if debug_code else ""), 200)
    return jsonify({
        "success": True,
        "debug_code": debug_code,  # 仅调试模式；真实模式为 None
        "debug_mode": bool(debug_code),
        "resend_seconds": _RESEND_SECONDS,
    })


@bp.route("/api/forgot/reset", methods=["POST"])
def reset_password():
    data = request.get_json(silent=True) or {}
    phone = (data.get("phone") or "").strip()
    code = (data.get("code") or "").strip()
    new_pw = data.get("new_password") or ""

    if not _check_phone(phone):
        return jsonify({"error": "该手机号未绑定找回服务"}), 400
    if phone != session.get("_forgot_phone"):
        return jsonify({"error": "请先获取验证码"}), 400
    if len(new_pw) < 6:
        return jsonify({"error": "新密码至少 6 位"}), 400

    attempts = session.get("_forgot_attempts", 0)
    if attempts >= _MAX_ATTEMPTS:
        return jsonify({"error": "尝试次数过多，请稍后重新获取验证码"}), 429
    session["_forgot_attempts"] = attempts + 1

    vid = session.get("_forgot_vid")
    ok, err = sms_otp.verify_code(phone, vid, code)
    if not ok:
        _auth().log_op(phone, "找回密码", "验证码校验失败", 401)
        return jsonify({"error": err or "验证码不正确"}), 400

    uid = _admin_uid()
    if uid is None:
        return jsonify({"error": "未找到管理员账号"}), 500
    ok, msg = _auth().update_user(uid, {"password": new_pw}, by="phone-recovery")
    if not ok:
        return jsonify({"error": msg}), 400

    # 成功：清理会话中的一次性状态
    for k in ("_forgot_vid", "_forgot_phone", "_forgot_last_send", "_forgot_attempts"):
        session.pop(k, None)
    _auth().log_op(phone, "找回密码", "admin 密码已通过手机验证码重置", 200)
    return jsonify({"success": True, "message": "密码已重置，请用新密码登录"})
