"""schema_version 版本化迁移框架(v1.3.6).

schema 版本一律用真实发布号(如 1.3.6),不用 1,2 这类内部序号 -- 日志和
后台页面所见即发布版本.触发方向:程序 SCHEMA_VERSION **大于** 数据库
版本 -> 存在待迁移,执行;数据库版本高于程序(代码被降级)-> 告警并跳过,
不用旧代码碰新库.启动初始化与后台'迁移数据库'共用
run_schema_migrations 同一入口.

版本戳记为履历表:每应用一级迁移追一行(version 主键 + applied_time +
note),'数据库当前版本'= 履历里语义化最高的一行.
"""

import re

import pytest
from sqlalchemy.exc import DBAPIError

from app import run_startup_schema_migrations
from app.database import (
    SCHEMA_VERSION,
    SCHEMA_VERSION_BASELINE,
    _drop_legacy_mail_setting,
    _migrate_schema_version,
    get_or_create_system_setting,
    get_schema_version,
    pending_schema_migrations,
    run_schema_migrations,
    schema_version_cmp,
    sync_schema_version,
)
from app.extensions import db
from app.models import SchemaVersion

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def _table_exists(name):
    return name in set(db.inspect(db.engine).get_table_names())


def _create_legacy_site_config():
    """造出 v1 旧库形态:site_config 表存在即可(缺列由迁移按默认值兼容)."""
    with db.engine.begin() as conn:
        conn.execute(db.text("DROP TABLE IF EXISTS site_config"))
        conn.execute(db.text("CREATE TABLE site_config (id INTEGER PRIMARY KEY, site_name VARCHAR(100))"))
        conn.execute(db.text("INSERT INTO site_config (id, site_name) VALUES (1, '旧库站点')"))


def _reset_to_legacy():
    """把测试库伪装成 v1 旧库:清掉版本履历 + 造出 site_config 旧表."""
    db.session.query(SchemaVersion).delete()
    db.session.commit()
    _create_legacy_site_config()


def test_fresh_db_is_stamped_current_and_has_no_pending(app, db):
    """全新库(conftest 已跑过迁移):直接戳当前版本,无待迁移,重复执行幂等."""
    assert get_schema_version() == SCHEMA_VERSION
    assert pending_schema_migrations() == []
    assert run_schema_migrations() == []


def test_legacy_db_detected_and_migrated_step_by_step(app, db):
    """旧库(site_config 存在,无版本行)-> 推断为单表时代基线 -> 迁移应用并戳记."""
    _reset_to_legacy()

    assert sync_schema_version() == SCHEMA_VERSION_BASELINE
    assert [v for v, _ in pending_schema_migrations()] == ["1.3.6", "1.4.0"]

    applied = run_schema_migrations()
    assert [v for v, _ in applied] == ["1.3.6", "1.4.0"]
    assert not _table_exists("site_config")
    assert get_schema_version() == SCHEMA_VERSION


def test_failed_migration_is_not_stamped_and_retries(app, db):
    """P1 回归:迁移函数抛异常时框架不戳记,版本不推进,修好后重试成功.

    若迁移函数内部吞掉异常,run_schema_migrations 仍会把该版本戳成'已应用',
    失败就再也不会重试 -- 用户配置丢失且无提示.这里验证:失败 -> 版本停在基线,
    旧表保留;修好原因后重试 -> 成功戳记并推进版本.
    """
    _reset_to_legacy()
    sync_schema_version()  # 推断基线 1.3.5 并戳记
    assert get_schema_version() == SCHEMA_VERSION_BASELINE

    # 制造复制失败:新表 site_setting 意外缺失
    with db.engine.begin() as conn:
        conn.execute(db.text("DROP TABLE site_setting"))

    # 表缺失在 SQLite 抛 OperationalError,MySQL 抛 ProgrammingError,
    # 统一以共同基类 DBAPIError 断言(不用宽泛的 Exception,见 ruff B017)
    with pytest.raises(DBAPIError):
        run_schema_migrations()

    # 失败不被误标为"已应用":版本停在基线,旧表保留
    assert get_schema_version() == SCHEMA_VERSION_BASELINE
    assert _table_exists("site_config")

    # 修好原因(重建缺失的新表)后重试即成功
    db.create_all()
    applied = run_schema_migrations()
    assert [v for v, _ in applied] == ["1.3.6", "1.4.0"]
    assert get_schema_version() == SCHEMA_VERSION
    assert not _table_exists("site_config")


def test_history_table_records_one_row_per_version(app, db):
    """履历表:基线推断 + 迁移各追一行,含应用时间与迁移说明;同版本不重复追行."""
    _reset_to_legacy()
    sync_schema_version()  # 推断基线 -> 追一行 1.3.5
    run_schema_migrations()  # 应用 1.3.6 -> 再追一行

    rows = db.session.scalars(db.select(SchemaVersion).order_by(SchemaVersion.version)).all()
    assert [r.version for r in rows] == [SCHEMA_VERSION_BASELINE, "1.3.6", SCHEMA_VERSION]
    assert all(TS_RE.match(r.applied_time) for r in rows)
    assert "inferred" in rows[0].note
    assert "site_config" in rows[1].note

    # 幂等:同一版本再戳一次只刷新那一行,不新增
    run_schema_migrations()
    versions = db.session.scalars(db.select(SchemaVersion.version)).all()
    assert sorted(versions) == [SCHEMA_VERSION_BASELINE, "1.3.6", SCHEMA_VERSION]


def test_db_ahead_of_code_is_never_migrated(app, db, caplog):
    """数据库版本高于程序(代码被降级):待迁移恒为空,不执行任何迁移."""
    db.session.add(SchemaVersion(version="99.0.0", applied_time="2026-01-01T00:00:00Z"))
    db.session.commit()

    assert pending_schema_migrations() == []
    assert run_schema_migrations() == []
    assert get_schema_version() == "99.0.0"

    # quiet=True 抑制"请先升级程序"告警(维护闸门每请求重查,避免刷屏)
    with caplog.at_level("WARNING", logger="blog"):
        caplog.clear()
        pending_schema_migrations(quiet=False)
        assert any("higher than program version" in r.message for r in caplog.records)
        caplog.clear()
        pending_schema_migrations(quiet=True)
        assert caplog.records == []


def test_release_version_comparison():
    """发布号比较:语义化比较而非字典序("1.3.10" > "1.3.6" 是关键分歧点)."""
    assert schema_version_cmp("1.3.10", "1.3.6") > 0  # 字典序会给出错误结论
    assert schema_version_cmp(SCHEMA_VERSION, SCHEMA_VERSION) == 0
    assert schema_version_cmp("1.3.5", "1.3.6") < 0
    assert schema_version_cmp("v1.3.6", "1.3.6") == 0  # 容忍 v 前缀
    assert schema_version_cmp("1.3", "1.3.0") == 0  # 段数不足按 0 补齐
    assert schema_version_cmp("2.0.0", "1.3.6") > 0


def test_legacy_int_stamp_is_normalized_to_release_version(app, db):
    """本框架开发期曾短暂用过整数序号(未发布):老开发库的整数行映射为发布号.

    正式环境遇不到;这层兼容只为开发机上的旧库不报错,可继续迁移.
    """
    db.session.add(SchemaVersion(version="2", applied_time="2026-01-01T00:00:00Z"))
    db.session.commit()

    assert get_schema_version() == "1.3.6"
    assert [v for v, _ in pending_schema_migrations()] == ["1.4.0"]


def test_v1_single_row_table_is_rebuilt_into_history(app, db):
    """开发期单行结构(id 主键)-> 履历表(version 主键)重建,保留最新戳记."""
    db.session.query(SchemaVersion).delete()
    db.session.commit()
    with db.engine.begin() as conn:
        conn.execute(db.text("DROP TABLE schema_version"))
        conn.execute(
            db.text(
                "CREATE TABLE schema_version (id INTEGER PRIMARY KEY, version VARCHAR(20), applied_time VARCHAR(50))"
            )
        )
        conn.execute(db.text("INSERT INTO schema_version (id, version, applied_time) VALUES (1, '1.3.5', '')"))
        conn.execute(db.text("INSERT INTO schema_version (id, version, applied_time) VALUES (2, '2', '')"))

    _migrate_schema_version()

    cols = {c["name"] for c in db.inspect(db.engine).get_columns("schema_version")}
    assert cols == {"version", "applied_time", "note"}
    assert not _table_exists("schema_version_v1_legacy")
    assert get_schema_version() == "1.3.6"  # 整数 2 -> 发布号 1.3.6


def test_startup_auto_mode_applies_migrations(app, db):
    """默认(BLOG_AUTO_MIGRATE=true):启动步骤直接执行迁移,不置维护标志."""
    _reset_to_legacy()

    run_startup_schema_migrations(app)

    assert app.config.get("SCHEMA_UPGRADE_PENDING") is None
    assert get_schema_version() == SCHEMA_VERSION
    assert not _table_exists("site_config")


def test_startup_manual_mode_leaves_db_untouched_and_flags_maintenance(app, db):
    """手动模式:启动只读不动库,置维护标志(等管理员在后台手动执行)."""
    _reset_to_legacy()
    app.config["AUTO_SCHEMA_MIGRATE"] = False

    run_startup_schema_migrations(app)

    assert app.config["SCHEMA_UPGRADE_PENDING"] is True
    assert _table_exists("site_config")  # 库未被改动
    assert sync_schema_version() == SCHEMA_VERSION_BASELINE


def test_startup_step_never_blocks_startup_on_error(app, db, monkeypatch):
    """启动步骤遇异常只告警:数据库暂时不可用不应让整个应用起不来."""
    import app.database as database_module

    def boom(*args, **kwargs):
        raise RuntimeError("db 不可用")

    monkeypatch.setattr(database_module, "run_schema_migrations", boom)
    run_startup_schema_migrations(app)  # 不抛异常：应用本身仍能启动
    # 异常不再静默放行：置维护标志，闸门对外返回 503 升级页，
    # 避免带未迁移 schema 继续服务
    assert app.config.get("SCHEMA_UPGRADE_PENDING") is True


def test_startup_refuses_boot_when_db_ahead(app, db):
    """降级守卫:库版本高于程序 -> 默认抛 RuntimeError 拒绝启动.

    fail-fast(Sentry/NetBox 同款):异常必须真的传出去 -- create_app 构造失败,
    gunicorn/waitress 进程才起不来.守卫本身不动库.
    """
    db.session.add(SchemaVersion(version="99.0.0", applied_time="2026-01-01T00:00:00Z"))
    db.session.commit()
    app.config["ALLOW_SCHEMA_AHEAD"] = False

    with pytest.raises(RuntimeError, match="code has been downgraded"):
        run_startup_schema_migrations(app)

    # 守卫只拦截,不迁移,不戳记 -- 库保持原样,等运维决策
    assert get_schema_version() == "99.0.0"
    assert pending_schema_migrations(quiet=True) == []


def test_startup_escape_hatch_allows_db_ahead(app, db, caplog):
    """BLOG_ALLOW_SCHEMA_AHEAD=true:受控场景(滚动升级窗口)放行启动.

    只告警,不动库,不置维护标志 -- pending 本就为空,闸门不会启用.
    """
    db.session.add(SchemaVersion(version="99.0.0", applied_time="2026-01-01T00:00:00Z"))
    db.session.commit()
    app.config["ALLOW_SCHEMA_AHEAD"] = True

    with caplog.at_level("WARNING"):
        run_startup_schema_migrations(app)  # 不抛异常

    assert any("allowed startup" in r.message for r in caplog.records)
    assert app.config.get("SCHEMA_UPGRADE_PENDING") is None
    assert get_schema_version() == "99.0.0"


def test_startup_guard_tolerates_unreadable_schema_version(app, db, monkeypatch):
    """版本读不出(表未建/库暂时不可达)不属于降级:守卫跳过,启动流程照常.

    拦截条件是'读到明确更高的版本',读不到就交给下方既有的容错路径 --
    否则首次部署(表还没建)或数据库抖动会被误判成降级,拦死启动.
    """
    import app.database as database_module

    def boom():
        raise RuntimeError("schema_version 表不存在")

    monkeypatch.setattr(database_module, "get_schema_version", boom)

    run_startup_schema_migrations(app)  # 不抛异常,正常走迁移流程

    assert app.config.get("SCHEMA_UPGRADE_PENDING") is None


def test_gate_blocks_site_and_allows_login_paths(client, app, db):
    """维护闸门:普通页面 503 且渲染独立升级页;登录/静态资源照常放行."""
    _reset_to_legacy()
    app.config["SCHEMA_UPGRADE_PENDING"] = True

    rv = client.get("/")
    assert rv.status_code == 503
    html = rv.get_data(as_text=True)
    assert "Site under maintenance" in html
    assert "1.3.6" in html  # 目标版本
    assert _table_exists("site_config")  # 被拦下来的请求没动库

    assert client.get("/admin/login").status_code == 200
    assert client.get("/static/css/themes.css").status_code == 200


def test_gate_self_clears_when_migration_completed_elsewhere(login_admin, app, db):
    """自恢复:另一 worker/CLI 完成迁移后,闸门下次请求自动解除(无需重启)."""
    _reset_to_legacy()
    app.config["SCHEMA_UPGRADE_PENDING"] = True
    assert login_admin.get("/").status_code == 503

    run_schema_migrations()  # 模拟另一进程完成迁移
    rv = login_admin.get("/")
    assert rv.status_code == 200
    assert app.config["SCHEMA_UPGRADE_PENDING"] is False


def test_manual_migration_from_admin_page_clears_gate(login_admin, app, db):
    """手动模式全流程:登录(放行)-> 迁移页放行 -> 执行迁移 -> 站点恢复."""
    _reset_to_legacy()
    app.config["SCHEMA_UPGRADE_PENDING"] = True

    assert login_admin.get("/admin/migrate").status_code == 200
    rv = login_admin.post("/admin/migrate", follow_redirects=False)
    assert rv.status_code == 302
    assert get_schema_version() == SCHEMA_VERSION
    assert not _table_exists("site_config")
    assert login_admin.get("/").status_code == 200


def test_admin_migrate_page_shows_status_history_and_manual_mode(login_admin, app, db):
    """后台页面:状态卡片,迁移履历,手动模式标识与待迁移列表."""
    # 已是最新:显示最新提示 + 履历(至少一行当前版本)
    html = login_admin.get("/admin/migrate").get_data(as_text=True)
    assert "already at the latest schema version" in html
    assert "Migration history" in html
    assert SCHEMA_VERSION in html
    rv = login_admin.post("/admin/migrate", follow_redirects=False)
    assert rv.status_code == 302

    # 手动模式标识
    app.config["AUTO_SCHEMA_MIGRATE"] = False
    html = login_admin.get("/admin/migrate").get_data(as_text=True)
    assert "Manual mode" in html

    # 伪装旧库:显示待迁移列表,POST 手动触发后版本推进,旧表消失
    app.config["AUTO_SCHEMA_MIGRATE"] = True
    _reset_to_legacy()
    html = login_admin.get("/admin/migrate").get_data(as_text=True)
    assert "site_setting" in html  # 待迁移说明文字
    rv = login_admin.post("/admin/migrate", follow_redirects=False)
    assert rv.status_code == 302
    assert get_schema_version() == SCHEMA_VERSION
    assert not _table_exists("site_config")
    html = login_admin.get("/admin/migrate").get_data(as_text=True)
    assert "already at the latest schema version" in html


def test_admin_backup_page_renders_with_history_table(login_admin):
    """回归:履历表结构下备份页的 mysqldump/mysql 分支仍可渲染."""
    rv = login_admin.get("/admin/backup")
    assert rv.status_code == 200


def test_banner_withdraw_and_activate_stamp_update_time(login_admin, db):
    """banner.update_time:撤回/重新启用各自刷新(撤回后它就是'撤回时间')."""
    from app.models import Banner

    banner = Banner(img_path="/uploads/banner/x.jpg", title="轮播A", create_time="2026-01-01T00:00:00Z")
    db.session.add(banner)
    db.session.commit()

    rv = login_admin.post(f"/banner/withdraw/{banner.id}", follow_redirects=False)
    assert rv.status_code == 302
    db.session.refresh(banner)
    assert banner.is_active is False
    assert TS_RE.match(banner.update_time or "")

    rv = login_admin.post(f"/banner/activate/{banner.id}", follow_redirects=False)
    assert rv.status_code == 302
    db.session.refresh(banner)
    assert banner.is_active is True
    assert TS_RE.match(banner.update_time or "")

    html = login_admin.get("/banner/").get_data(as_text=True)
    assert "Last changed" in html


def test_login_attempt_stamps_update_time(client, db):
    """login_attempt.update_time:登录失败时刷新(v1.3.6 起该列随失败写入)."""
    from app.models import LoginAttempt

    rv = client.post("/admin/login", data={"username": "admin", "password": "wrong-password"}, follow_redirects=False)
    assert rv.status_code == 200  # 验证失败,原地重渲染登录页
    rec = db.session.scalar(db.select(LoginAttempt).filter_by(username="admin"))
    assert rec is not None and rec.fail_count >= 1
    assert TS_RE.match(rec.update_time or "")


def test_account_page_shows_login_history(login_admin, db):
    """登录历史页展示用户名、IP、日期与结果."""
    from app.models import LoginHistory
    from app.timeutil import utc_now_str

    db.session.add(LoginHistory(username="admin", ip="10.0.0.9", success=False, create_time=utc_now_str()))
    db.session.commit()
    html = login_admin.get("/admin/account").get_data(as_text=True)
    assert "Login History" in html
    assert "10.0.0.9" in html
    assert "Username" in html


def test_legacy_mail_setting_is_migrated_and_dropped(app, db):
    """旧库升级:SMTP 配置复制到 system_settings 后删除 mail_setting 表."""
    with db.engine.begin() as conn:
        conn.execute(
            db.text(
                "CREATE TABLE mail_setting (id INTEGER PRIMARY KEY, mail_host VARCHAR(200), mail_port INTEGER, "
                "mail_user VARCHAR(200), mail_password VARCHAR(200), mail_from VARCHAR(200), "
                "mail_use_ssl BOOLEAN, mail_use_tls BOOLEAN)"
            )
        )
        conn.execute(
            db.text(
                "INSERT INTO mail_setting "
                "(id, mail_host, mail_port, mail_user, mail_password, mail_from, mail_use_ssl, mail_use_tls) "
                "VALUES (1, 'smtp.legacy.com', 465, 'u', 'p', 'f@x.com', 1, 0)"
            )
        )
    setting = get_or_create_system_setting()
    setting.mail_host = ""
    db.session.commit()

    _drop_legacy_mail_setting()

    db.session.refresh(setting)
    assert setting.mail_host == "smtp.legacy.com"
    assert setting.mail_port == 465
    assert not _table_exists("mail_setting")
