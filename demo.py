from app import create_app as create_workspace


def create_app():
    return create_workspace({'DEMO_MODE': True, 'SESSION_COOKIE_NAME': 'opendcai_http_test'})
