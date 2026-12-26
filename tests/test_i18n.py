"""国际化与通用路由测试."""


def test_default_locale_en(client):
    """默认语言为英文"""
    rv = client.get("/")
    assert rv.status_code == 200
    assert b"Home" in rv.data


def test_set_lang_en(client):
    """切换到英文后页面应展示英文"""
    client.post("/set_lang/en", follow_redirects=True)
    rv = client.get("/")
    assert rv.status_code == 200
    assert b"Home" in rv.data


def test_set_lang_zh_cn(client):
    """切换回中文应展示中文"""
    client.post("/set_lang/en")
    client.post("/set_lang/zh_CN")
    rv = client.get("/")
    assert "首页".encode() in rv.data


def test_set_lang_invalid_ignored(client):
    """非法语言代码应被忽略(不改变当前 locale)"""
    client.post("/set_lang/fr")
    rv = client.get("/")
    assert rv.status_code == 200
    # 默认 en
    assert b"Home" in rv.data


def test_set_lang_redirects_back(client):
    """切换语言应重定向回原页面"""
    rv = client.post("/set_lang/en", follow_redirects=False)
    assert rv.status_code == 302


def test_accept_language_header_en(client):
    """Accept-Language: en 应使用英文"""
    rv = client.get("/", headers={"Accept-Language": "en"})
    assert rv.status_code == 200
    assert b"Home" in rv.data


def test_accept_language_header_zh(client):
    """Accept-Language: zh 应使用中文"""
    rv = client.get("/", headers={"Accept-Language": "zh-CN,zh;q=0.9"})
    assert rv.status_code == 200
    assert "首页".encode() in rv.data


def test_robots_txt(client):
    """robots.txt 应可访问"""
    rv = client.get("/robots.txt")
    assert rv.status_code == 200
    assert b"User-agent" in rv.data
    assert b"Allow" in rv.data
    assert rv.mimetype == "text/plain"


def test_lang_switch_link_present(client):
    """页面应包含语言切换链接"""
    rv = client.get("/")
    assert b"/set_lang/" in rv.data


def test_english_translation_loaded(app):
    """英文 .mo 翻译应已加载并工作（英文 msgid 恒等）"""
    with app.test_request_context("/", headers={"Accept-Language": "en"}):
        from flask_babel import _

        assert _("Home") == "Home"
        assert _("Log In") == "Log In"


def test_chinese_translation_loaded(app):
    """中文 .mo 翻译应已加载并工作（英文 msgid → 中文）"""
    with app.test_request_context("/", headers={"Accept-Language": "zh-CN"}):
        from flask_babel import _

        assert _("Home") == "首页"


def test_comment_manage_translations_loaded_zh(app):
    """评论管理相关词条应已编译进中文 .mo"""
    with app.test_request_context("/", headers={"Accept-Language": "zh-CN"}):
        from flask_babel import _

        assert _("Comment Management") == "评论管理"
        assert _("No comments yet") == "暂无评论"
        assert _("Delete this reply?") == "确认删除该回复？"


def test_admin_menu_translations_zh(app):
    """后台菜单/操作词条在中文下不得回退为英文（回归:反向映射被陈旧词条污染）"""
    with app.test_request_context("/", headers={"Accept-Language": "zh-CN"}):
        from flask_babel import _

        assert _("Article Management") == "文章管理"
        assert _("Banner List") == "轮播图列表"
        assert _("Recall") == "撤回"
        assert _("Recalled to drafts") == "已撤回至草稿箱"
        assert _("No published articles") == "暂无已发布文章"
