# -*- coding: utf-8 -*-
"""只读挂载 cn-math-taxonomy 静态站点到 /math/ 前缀。

设计原则：
- 完全隔离：单独文件，app.py 仅 try 挂载，任何异常都不影响 Kronos 主程序。
- 只读：没有任何写操作、不碰数据库、不走登录（auth.py PUBLIC_PATHS 放行 /math）。
- 路径安全：用 os.path.commonpath 校验，杜绝目录穿越。
- 性能：公网 HTTP 下 Service Worker 无法注册，故用 HTTP 层优化——
  * 文本资源(json/js/css/html) gzip 压缩，压缩结果按 mtime 缓存在内存；
  * 统一 Cache-Control: public, max-age=86400 + ETag，二次请求回 304 或走浏览器缓存。
  站点根目录可通过环境变量 MATH_SITE_ROOT 覆盖，默认 C:\\kronos\\math_site。
"""
import os
import gzip
import mimetypes
from flask import Blueprint, send_from_directory, abort, Response, request

math_bp = Blueprint("math_site", __name__)
_SITE_ROOT = os.environ.get("MATH_SITE_ROOT", r"C:\kronos\math_site")
math_bp.config_root = _SITE_ROOT

# 绝对路径 -> (mtime_ns, raw_bytes, gz_bytes)
_GZ_CACHE = {}
_MAX_CACHE_BYTES = 64 * 1024 * 1024  # 缓存上限，超过则清空重建
_TEXT_EXT = ('.json', '.js', '.css', '.html', '.htm', '.webmanifest', '.svg', '.txt', '.xml', '.map')

_CT_OVERRIDE = {
    '.js': 'application/javascript; charset=utf-8',
    '.json': 'application/json; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.html': 'text/html; charset=utf-8',
    '.htm': 'text/html; charset=utf-8',
    '.webmanifest': 'application/manifest+json',
    '.svg': 'image/svg+xml',
}


def _root():
    return getattr(math_bp, "config_root", _SITE_ROOT)


def _etag(st):
    return '"%x-%x"' % (st.st_mtime_ns, st.st_size)


def _resolve(root, path):
    rel = path.strip('/\\')
    if rel == '':
        full = os.path.join(root, 'index.html')
    else:
        full = os.path.join(root, rel.replace('/', os.sep))
        if os.path.isdir(full):
            full = os.path.join(full, 'index.html')
    root_abs = os.path.abspath(root)
    full_abs = os.path.abspath(full)
    try:
        if os.path.commonpath([root_abs, full_abs]) != root_abs:
            return None
    except ValueError:
        return None
    if not os.path.isfile(full_abs):
        return None
    return full_abs


@math_bp.route('/math/', defaults={'path': ''})
@math_bp.route('/math/<path:path>')
def math_static(path):
    root = _root()
    if not os.path.isdir(root):
        abort(404)
    full = _resolve(root, path)
    if not full:
        abort(404)
    st = os.stat(full)
    etag = _etag(st)

    # 条件请求 → 304，零传输
    if request.headers.get('If-None-Match') == etag:
        r = Response(status=304)
        r.headers['ETag'] = etag
        r.headers['Cache-Control'] = 'public, max-age=86400'
        return r

    ext = os.path.splitext(full)[1].lower()
    if ext in _TEXT_EXT:
        cached = _GZ_CACHE.get(full)
        if not cached or cached[0] != st.st_mtime_ns:
            raw = open(full, 'rb').read()
            if sum(len(v[1]) for v in _GZ_CACHE.values()) > _MAX_CACHE_BYTES:
                _GZ_CACHE.clear()
            _GZ_CACHE[full] = (st.st_mtime_ns, raw, gzip.compress(raw, 4))
            cached = _GZ_CACHE[full]
        accept_gzip = 'gzip' in request.headers.get('Accept-Encoding', '').lower()
        body = cached[2] if accept_gzip else cached[1]
        ctype = _CT_OVERRIDE.get(ext) or mimetypes.guess_type(full)[0] or 'application/octet-stream'
        r = Response(body, content_type=ctype)
        if accept_gzip:
            r.headers['Content-Encoding'] = 'gzip'
        r.headers['Content-Length'] = str(len(body))
    else:
        r = send_from_directory(os.path.dirname(full), os.path.basename(full))

    r.headers['ETag'] = etag
    r.headers['Cache-Control'] = 'public, max-age=86400'
    return r
