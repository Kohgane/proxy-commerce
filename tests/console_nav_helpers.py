"""권한별로 생성하는 메뉴는 템플릿 원문 대신 렌더 결과에서 검사한다."""


def sidebar_markup():
    from src.order_webhook import app
    from src.seller_console.nav import tree

    with app.test_request_context("/seller/dashboard"):
        menu = app.jinja_env.get_template("partials/_nav_tree.html").module
        return str(menu.sidebar(tree(is_admin=True, advanced=True, owner_ok=True, shared=True)))
