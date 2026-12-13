"""数据库备份/恢复子进程调用测试.

回归重点:mysql/mysqldump 客户端的'禁用 TLS'写法不统一 -- MariaDB 客户端
(镜像内 default-mysql-client)与 MySQL ≤8.0 用 ``--skip-ssl``,MySQL 8.4 客户端
已移除该写法(仅认 ``--ssl-mode=DISABLED``).硬编码 ``--skip-ssl`` 会让 MySQL 8.4
客户端以 exit 2(unknown option)直接失败.

更关键的是**探测不可信**:``mysql --skip-ssl --version`` 会打印版本并以 0 退出
(mysql 客户端对 ``--version`` 提前返回,不再校验其余选项),于是 ``--skip-ssl``
被误判为可用,直到真正恢复时才以 exit 2 失败;而 ``mysqldump --skip-ssl --version``
却会正常报错.因此改为行为驱动:先用首选参数真跑一次,客户端报'未知选项'就换
下一个候选重试(未知选项在参数解析阶段即失败,不连库,不写库),跑通后缓存结论;
密码错误/权限不足等非参数类错误直接透出 stderr,不做重试.
"""

import zipfile

import pytest

from app.admin import routes as admin_routes


class _Completed:
    """subprocess.CompletedProcess 的最小替身"""

    def __init__(self, returncode=0, stdout=b"", stderr=b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


@pytest.fixture(autouse=True)
def _clear_tls_cache():
    """跑通的参数有缓存,用例间必须清空避免串味"""
    admin_routes._client_args_cache.clear()
    yield
    admin_routes._client_args_cache.clear()


def _db_client(tls_args, extra_args=()):
    """把候选参数拼成一条类似备份/恢复的命令行"""
    return ["mysqldump", *tls_args, *extra_args]


def test_cmd_builders_place_tls_args_and_avoid_password_on_argv():
    """命令拼装:TLS 参数夹在中间,口令不进命令行(走 MYSQL_PWD 环境变量)"""
    creds = {"host": "db", "user": "blog", "pwd": "s3cret", "db": "flask_blog"}
    dump_cmd = admin_routes._mysqldump_cmd(
        creds, ("--ssl-mode=DISABLED",), ("--no-tablespaces", "--set-gtid-purged=OFF")
    )
    assert dump_cmd[0] == "mysqldump"
    assert "--ssl-mode=DISABLED" in dump_cmd
    assert "--single-transaction" in dump_cmd and "--no-tablespaces" in dump_cmd
    assert "--set-gtid-purged=OFF" in dump_cmd
    assert dump_cmd[-5:] == ["-h", "db", "-u", "blog", "flask_blog"]
    assert "s3cret" not in dump_cmd  # 口令不得出现在进程列表里
    # extra_args 缺省为空:纯 TLS 维度调用不掺杂兼容参数
    assert "--no-tablespaces" not in admin_routes._mysqldump_cmd(creds, ())
    restore_cmd = admin_routes._mysql_restore_cmd(creds, ())
    assert restore_cmd[0] == "mysql"
    assert "--connect-timeout=10" in restore_cmd
    assert "--skip-ssl" not in restore_cmd
    assert restore_cmd[-5:] == ["-h", "db", "-u", "blog", "flask_blog"]


def test_default_prefers_verified_tls(monkeypatch):
    """默认必须校验证书与主机名，不接受禁用 TLS 的候选组合。"""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return _Completed(returncode=0)

    monkeypatch.delenv("BLOG_MYSQL_TLS_MODE", raising=False)
    monkeypatch.delenv("BLOG_MYSQL_SSL_CA", raising=False)
    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    admin_routes._run_db_client(_db_client, "mysqldump", {})
    assert calls == [["mysqldump", "--ssl-mode=VERIFY_IDENTITY"]]
    assert admin_routes._client_args_cache["mysqldump"] == (("--ssl-mode=VERIFY_IDENTITY",), ())


def test_tls_ca_is_passed_to_client(monkeypatch):
    """自定义 CA 路径进入 mysqldump 命令行。"""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return _Completed(returncode=0)

    monkeypatch.delenv("BLOG_MYSQL_TLS_MODE", raising=False)
    monkeypatch.setenv("BLOG_MYSQL_SSL_CA", "/etc/ssl/mysql-ca.pem")
    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    admin_routes._run_db_client(_db_client, "mysqldump", {})
    assert calls == [["mysqldump", "--ssl-mode=VERIFY_IDENTITY", "--ssl-ca", "/etc/ssl/mysql-ca.pem"]]


def test_disabled_tls_requires_explicit_opt_in(monkeypatch):
    """禁用 TLS 必须同时设置显式例外开关。"""
    monkeypatch.setenv("BLOG_MYSQL_TLS_MODE", "disabled")
    monkeypatch.delenv("BLOG_MYSQL_TLS_ALLOW_DISABLED", raising=False)
    with pytest.raises(RuntimeError, match="BLOG_MYSQL_TLS_ALLOW_DISABLED"):
        admin_routes._mysql_tls_args()


def test_disabled_tls_with_opt_in_uses_compatibility_candidates(monkeypatch):
    """显式例外下保留不同客户端的禁用参数候选顺序。"""
    monkeypatch.setenv("BLOG_MYSQL_TLS_MODE", "disabled")
    monkeypatch.setenv("BLOG_MYSQL_TLS_ALLOW_DISABLED", "true")
    assert admin_routes._mysql_tls_args() == admin_routes._TLS_DISABLE_CANDIDATES


def test_no_version_probe_is_used(monkeypatch):
    """不再用 `--version` 探测(mysql 客户端会忽略未知选项并以 0 退出,结论不可信)"""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return _Completed(returncode=0)

    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    admin_routes._run_db_client(_db_client, "mysqldump", {})
    assert all("--version" not in cmd for cmd in calls)


def test_verified_flag_is_reused_without_retry(monkeypatch):
    """跑通的写法写入缓存:后续调用直接使用,不再多跑一次注定失败的命令"""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return _Completed(returncode=0)

    monkeypatch.delenv("BLOG_MYSQL_TLS_MODE", raising=False)
    monkeypatch.delenv("BLOG_MYSQL_SSL_CA", raising=False)
    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    for _ in range(2):
        admin_routes._run_db_client(_db_client, "mysql", {})
    assert calls == [
        ["mysqldump", "--ssl-mode=VERIFY_IDENTITY"],
        ["mysqldump", "--ssl-mode=VERIFY_IDENTITY"],
    ]


def test_tls_verification_failure_does_not_fall_back(monkeypatch):
    """证书校验失败是连接错误，不得自动退回无 TLS。"""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return _Completed(returncode=1, stderr=b"SSL connection error: certificate verify failed")

    monkeypatch.delenv("BLOG_MYSQL_TLS_MODE", raising=False)
    monkeypatch.delenv("BLOG_MYSQL_SSL_CA", raising=False)
    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="certificate verify failed"):
        admin_routes._run_db_client(_db_client, "mysql", {})
    assert len(calls) == 1


def test_verify_ca_falls_back_from_identity_when_unsupported(monkeypatch):
    """客户端不认 VERIFY_IDENTITY 时使用 VERIFY_CA，不降级为无校验。"""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if "--ssl-mode=VERIFY_IDENTITY" in cmd:
            return _Completed(returncode=2, stderr=b"mysql: [ERROR] unknown option '--ssl-mode=VERIFY_IDENTITY'.")
        return _Completed(returncode=0)

    monkeypatch.setenv("BLOG_MYSQL_TLS_MODE", "verify-identity")
    monkeypatch.delenv("BLOG_MYSQL_SSL_CA", raising=False)
    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    admin_routes._run_db_client(_db_client, "mysqldump", {})
    assert calls == [
        ["mysqldump", "--ssl-mode=VERIFY_IDENTITY"],
        ["mysqldump", "--ssl-mode=VERIFY_CA"],
    ]


def test_retry_keeps_dump_payload_for_restore(monkeypatch):
    """恢复时首个候选不被识别会重试:dump 数据必须同样喂给重试的那次调用"""
    payloads = []
    dump = b"CREATE TABLE t (id INT);\n"

    def fake_run(cmd, **kwargs):
        payloads.append(kwargs.get("input"))
        return _Completed(
            returncode=2 if "--ssl-mode=VERIFY_IDENTITY" in cmd else 0,
            stderr=b"mysql: [ERROR] unknown option '--ssl-mode=VERIFY_IDENTITY'.",
        )

    monkeypatch.delenv("BLOG_MYSQL_TLS_MODE", raising=False)
    monkeypatch.delenv("BLOG_MYSQL_SSL_CA", raising=False)
    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    admin_routes._run_db_client(_db_client, "mysql", {}, input=dump, timeout=120)
    assert payloads == [dump, dump]


def test_non_tls_failure_is_not_retried(monkeypatch):
    """密码错误/权限不足等非参数类错误不重试,stderr 原样透出"""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return _Completed(returncode=1, stderr=b"mysqldump: Got error: 1045: Access denied for user")

    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="Access denied"):
        admin_routes._run_db_client(_db_client, "mysqldump", {})
    assert len(calls) == 1


def test_run_db_client_reports_missing_binary(monkeypatch):
    """客户端缺失给出可读提示"""

    def fake_run(cmd, **kwargs):
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="mysqldump client not found"):
        admin_routes._run_db_client(_db_client, "mysqldump", {})


def test_run_db_client_falls_back_to_exit_code(monkeypatch):
    """客户端异常退出但没输出 stderr 时,至少报出退出码"""

    def fake_run(cmd, **kwargs):
        return _Completed(returncode=7, stderr=b"")

    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="exited with code 7"):
        admin_routes._run_db_client(_db_client, "mysqldump", {})


def test_create_backup_requires_verified_tls_and_writes_zip(app, monkeypatch, tmp_path):
    """备份默认要求证书校验，dump 内容写入 zip。"""
    monkeypatch.setenv("BLOG_DB_TYPE", "mysql")
    monkeypatch.delenv("BLOG_MYSQL_TLS_MODE", raising=False)
    monkeypatch.delenv("BLOG_MYSQL_SSL_CA", raising=False)
    monkeypatch.setenv("BLOG_MYSQL_PWD", "s3cret-tls-probe")
    calls = []
    envs = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        envs.append(kwargs.get("env") or {})
        return _Completed(returncode=0, stdout=b"CREATE TABLE t (id INT);\n")

    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    name = admin_routes._create_backup(str(tmp_path))
    assert name.startswith("mysql_backup_") and name.endswith(".zip")
    assert calls[-1][0] == "mysqldump"
    assert "--ssl-mode=VERIFY_IDENTITY" in calls[-1]
    assert "--skip-ssl" not in calls[-1]
    assert "--single-transaction" in calls[-1] and "--no-tablespaces" in calls[-1]
    # 口令走 MYSQL_PWD 环境变量而非命令行,避免出现在进程列表里
    assert envs[-1]["MYSQL_PWD"] == "s3cret-tls-probe"
    with zipfile.ZipFile(tmp_path / name) as zf:
        assert zf.read(zf.namelist()[0]) == b"CREATE TABLE t (id INT);\n"


def test_create_backup_reports_client_stderr(app, monkeypatch, tmp_path):
    """客户端报错时把 stderr 透给用户(回归:曾经只剩 exit status 2)"""
    monkeypatch.setenv("BLOG_DB_TYPE", "mysql")

    def fake_run(cmd, **kwargs):
        return _Completed(returncode=1, stderr=b"mysqldump: Got error: 2002: Can't connect to local server")

    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="Can't connect to local server"):
        admin_routes._create_backup(str(tmp_path))


def _extra_client(tls_args, extra_args=()):
    """带 extra 维度的命令拼装替身(模拟备份路径的真实调用形态)"""
    return ["mysqldump", *tls_args, *extra_args]


def test_old_client_rejecting_no_tablespaces_falls_back(monkeypatch):
    """老客户端(MySQL 8.0.21 前无 --no-tablespaces):退掉该参数保留 GTID 参数重试."""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if "--no-tablespaces" in cmd:
            return _Completed(returncode=2, stderr=b"mysqldump: [ERROR] unknown option '--no-tablespaces'.")
        return _Completed(returncode=0)

    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    admin_routes._run_db_client(
        _extra_client, "mysqldump", {}, extra_candidates=admin_routes._MYSQLDUMP_EXTRA_CANDIDATES
    )
    # 第一次带 --no-tablespaces 失败,重试保留同 TLS,退掉 --no-tablespaces
    assert calls == [
        ["mysqldump", "--ssl-mode=VERIFY_IDENTITY", "--no-tablespaces", "--set-gtid-purged=OFF"],
        ["mysqldump", "--ssl-mode=VERIFY_IDENTITY", "--set-gtid-purged=OFF"],
    ]
    assert admin_routes._client_args_cache["mysqldump"] == (
        ("--ssl-mode=VERIFY_IDENTITY",),
        ("--set-gtid-purged=OFF",),
    )


def test_privilege_error_is_not_retried(monkeypatch):
    """非 root 账号权限类报错(如缺 PROCESS)不是 unknown option,不重试,stderr 原样透出."""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return _Completed(
            returncode=1,
            stderr=b"mysqldump: Error: 'Access denied; you need (at least one of) the PROCESS privilege(s)'",
        )

    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="PROCESS privilege"):
        admin_routes._run_db_client(
            _extra_client, "mysqldump", {}, extra_candidates=admin_routes._MYSQLDUMP_EXTRA_CANDIDATES
        )
    assert len(calls) == 1


def test_create_backup_carries_non_root_compat_flags(app, monkeypatch, tmp_path):
    """备份命令默认带上非 root 兼容参数(首选候选),口令仍走环境变量."""
    monkeypatch.setenv("BLOG_DB_TYPE", "mysql")
    monkeypatch.delenv("BLOG_MYSQL_TLS_MODE", raising=False)
    monkeypatch.delenv("BLOG_MYSQL_SSL_CA", raising=False)
    monkeypatch.setenv("BLOG_MYSQL_PWD", "s3cret-nr")
    cmds = []

    def fake_run(cmd, **kwargs):
        cmds.append(cmd)
        return _Completed(returncode=0, stdout=b"CREATE TABLE t (id INT);\n")

    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    admin_routes._create_backup(str(tmp_path))
    assert cmds[0][0] == "mysqldump"
    assert "--single-transaction" in cmds[0]
    assert "--no-tablespaces" in cmds[0]
    assert "--set-gtid-purged=OFF" in cmds[0]
    assert "--skip-add-locks" in cmds[0]


def test_rollback_mysql_restore_reimports_snapshot(app, db, monkeypatch, tmp_path):
    """恢复失败回滚:用恢复前快照重新导入,返回 True"""
    from app.models import Admin

    db.create_all()
    if not db.session.scalar(db.select(db.func.count(Admin.id))):
        db.session.add(Admin(username="admin", password="x", email="a@b.c"))
        db.session.commit()
    dump = b"CREATE TABLE admin (id INT);\nINSERT INTO admin VALUES (1);\n"
    snapshot = tmp_path / "mysql_backup_x_snapshot.zip"
    with zipfile.ZipFile(snapshot, "w") as zf:
        zf.writestr("mysql_backup_x.sql", dump)

    monkeypatch.setattr(admin_routes, "_backup_dir", lambda: str(tmp_path))
    monkeypatch.setattr(admin_routes, "_mysql_creds", lambda: {"host": "db", "user": "blog", "pwd": "p", "db": "blog"})
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd[0], kwargs.get("input")))
        return _Completed(returncode=0)

    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)
    # 内存 SQLite 下 dispose 会清空库,置为空操作
    monkeypatch.setattr(db.engine, "dispose", lambda *a, **k: None)

    assert admin_routes._rollback_mysql_restore("mysql_backup_x_snapshot.zip") is True
    assert len(calls) == 1
    assert calls[0][0] == "mysql"
    assert b"CREATE TABLE admin" in calls[0][1]


def test_rollback_mysql_restore_failure_returns_false(app, monkeypatch, tmp_path):
    """回滚导入失败时返回 False,由调用侧进入恢复隔离状态"""
    snapshot = tmp_path / "mysql_backup_y_snapshot.zip"
    with zipfile.ZipFile(snapshot, "w") as zf:
        zf.writestr("mysql_backup_y.sql", b"CREATE TABLE t (id INT);\n")

    monkeypatch.setattr(admin_routes, "_backup_dir", lambda: str(tmp_path))
    monkeypatch.setattr(admin_routes, "_mysql_creds", lambda: {"host": "db", "user": "blog", "pwd": "p", "db": "blog"})

    def fake_run(cmd, **kwargs):
        return _Completed(returncode=1, stderr=b"mysql: access denied")

    monkeypatch.setattr(admin_routes.subprocess, "run", fake_run)

    assert admin_routes._rollback_mysql_restore("mysql_backup_y_snapshot.zip") is False


def test_restore_isolated_gate_blocks_business_requests(app, client):
    """回滚未完成时业务请求 503,登录与备份恢复入口放行"""
    app.config["RESTORE_ISOLATED"] = True
    try:
        rv = client.get("/")
        assert rv.status_code == 503
        rv = client.get("/admin/login")
        assert rv.status_code == 200
        rv = client.get("/admin/backup")
        assert rv.status_code == 302, "备份页未登录时走登录跳转,不被闸门拦截"
    finally:
        app.config["RESTORE_ISOLATED"] = False


def test_restore_isolated_marker_roundtrip(app, monkeypatch, tmp_path):
    """隔离状态落盘:置位写标记、解除删标记;启动流程据标记恢复状态"""
    import app.utils as utils_mod

    marker = tmp_path / "backups" / ".restore_isolated"
    monkeypatch.setattr(utils_mod, "project_root", lambda: str(tmp_path))

    admin_routes.mark_restore_isolated()
    assert app.config["RESTORE_ISOLATED"] is True
    assert marker.is_file()

    admin_routes.clear_restore_isolated()
    assert app.config["RESTORE_ISOLATED"] is False
    assert not marker.is_file()


def test_restore_isolated_marker_read_on_startup(monkeypatch, tmp_path):
    """重启后依据标记文件恢复隔离状态,半残库不因进程重启恢复对外服务"""
    import app.utils as utils_mod
    from app import create_app

    marker_dir = tmp_path / "backups"
    marker_dir.mkdir()
    (marker_dir / ".restore_isolated").write_text("x", encoding="utf-8")
    monkeypatch.setattr(utils_mod, "project_root", lambda: str(tmp_path))

    app2 = create_app("testing")
    assert app2.config["RESTORE_ISOLATED"] is True
