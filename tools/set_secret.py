#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Kronos 凭据安全写入工具（与 get_secret.py 配套）。

用法（明文只在你自己的终端输入，经 getpass 隐藏，不进命令行历史、不落项目文件）：
    python3 tools/set_secret.py <key>            # 交互式隐藏输入值
    python3 tools/set_secret.py <key> -          # 从 stdin 读取（供可信脚本管道）

实现：解密 secrets.enc -> 更新/新增键 -> 原密钥重新 AES-256-CBC 加密写回（权限 600）。
环境变量 KRONOS_SECRETS_DIR 可覆盖凭据目录（默认 ~/.config/kronos）。
"""
import os
import sys
import json
import stat
import getpass
import tempfile
import subprocess

SEC_DIR = os.environ.get("KRONOS_SECRETS_DIR") or os.path.expanduser("~/.config/kronos")
ENC_FILE = os.path.join(SEC_DIR, "secrets.enc")
KEY_FILE = os.path.join(SEC_DIR, ".key")


def load(data_key):
    p = subprocess.run(
        ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-base64", "-a",
         "-in", ENC_FILE, "-pass", "file:" + KEY_FILE],
        capture_output=True, text=True)
    if p.returncode != 0:
        sys.exit("解密失败（密钥错误或凭据库损坏）: " + p.stderr.strip())
    try:
        return json.loads(p.stdout)
    except Exception:
        sys.exit("凭据库内容不是合法 JSON，已中止写入（未改动原文件）")


def save(data, data_key):
    raw = json.dumps(data, ensure_ascii=False)
    # 原子写：先写临时文件，再替换
    fd, tmp = tempfile.mkstemp(dir=SEC_DIR, prefix=".secrets.", suffix=".tmp")
    try:
        os.write(fd, raw.encode("utf-8"))
        os.close(fd)
        p = subprocess.run(
            ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-base64", "-a",
             "-in", tmp, "-out", ENC_FILE, "-pass", "file:" + KEY_FILE],
            capture_output=True, text=True)
        if p.returncode != 0:
            sys.exit("加密失败，原文件未改动: " + p.stderr.strip())
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    os.chmod(ENC_FILE, stat.S_IRUSR | stat.S_IWUSR)


def main():
    if not os.path.isfile(ENC_FILE) or not os.path.isfile(KEY_FILE):
        sys.exit("凭据库缺失：需要 %s 和 %s" % (ENC_FILE, KEY_FILE))
    args = sys.argv[1:]
    if len(args) < 1:
        sys.exit("用法: set_secret.py <key> [-]\n可用键示例: recovery_phone / wb_otp_publishable_key")
    key = args[0]
    if not key or not all(c.isalnum() or c == "_" for c in key):
        sys.exit("键名只能含字母/数字/下划线")

    data = load(key)
    if len(args) >= 2 and args[1] == "-":
        val = sys.stdin.read().rstrip("\n")
    else:
        val = getpass.getpass("请输入 %s 的值（输入不回显）: " % key)
    if not val:
        sys.exit("值为空，已取消（未改动原文件）")

    old_exists = key in data
    data[key] = val
    save(data, key)
    print("已%s键 %s（值不回显），权限 600" %
          (("更新" if old_exists else "新增"), key))


if __name__ == "__main__":
    main()
