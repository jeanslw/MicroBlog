"""部署配置静态校验。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_nginx_log_format_redacts_reset_path():
    config = (ROOT / "nginx" / "nginx.conf").read_text(encoding="utf-8")
    assert "log_format microblog_escape" in config
    assert "$request_method" in config
    assert "$request_uri" in config.split("map $request_uri", 1)[1]
    assert "~^/admin/reset/[^?\\s]+(\\?.*)?$" in config
    assert "access_log /var/log/nginx/access.log microblog_escape;" in config
    assert '$request"' not in config


def test_nginx_body_size_covers_flask_limit():
    config = (ROOT / "nginx" / "nginx.conf").read_text(encoding="utf-8")
    assert "client_max_body_size 17m;" in config
