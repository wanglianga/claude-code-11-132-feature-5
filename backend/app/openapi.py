"""Terse but complete OpenAPI 3.1 document served at /openapi.json with Swagger UI at /docs."""
from fastapi.openapi.utils import get_openapi

TAGS = [
    {"name": "meta", "description": "健康检查、本地账号与样例元信息"},
    {"name": "forms", "description": "设计器：读取/保存定义、校验、发布不可变版本"},
    {"name": "engine", "description": "条件求值：服务端复核、编译计划重建、性能对照"},
    {"name": "drafts", "description": "草稿：绑定版本、乐观锁保存、隐藏字段暂存"},
    {"name": "submissions", "description": "正式提交：幂等请求号、服务端复核、列表"},
    {"name": "coverage", "description": "有界覆盖检查：声明测试域、用例生成、隔离运行与回归集"},
]


def install(app):
    def custom():
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(
            title="条件登记表平台 API",
            version="1.0.0",
            description=(
                "设计者用文本/布尔/单选/十进制定点字段建表，显示条件只允许相等、数值比较与与或非。"
                "发布产生不可变版本；草稿绑定版本；提交按请求号幂等并做服务端复核。"
                "所有数据为虚构样例，不接入任何外部政务系统。"
            ),
            routes=app.routes,
            tags=TAGS,
        )
        for path, ops in schema.get("paths", {}).items():
            for method, op in ops.items():
                if method == "get" and path.startswith("/api/forms"):
                    op.setdefault("tags", ["forms"])
                if path.startswith("/api/versions") or path.startswith("/api/forms/{form_id}/preview") or path == "/api/bench" or path.endswith("/bench"):
                    op.setdefault("tags", ["engine"])
                elif path.startswith("/api/coverage") or "/coverage" in path:
                    op.setdefault("tags", ["coverage"])
                elif path.startswith("/api/drafts"):
                    op.setdefault("tags", ["drafts"])
                elif path.startswith("/api/submissions"):
                    op.setdefault("tags", ["submissions"])
                elif path in ("/api/health", "/api/meta", "/api/accounts", "/api/me"):
                    op.setdefault("tags", ["meta"])
        schema.setdefault("components", {}).setdefault("securitySchemes", {})["LocalUser"] = {
            "type": "apiKey",
            "in": "header",
            "name": "X-User",
            "description": "本地账号：admin（设计者）/ clerk（填写员）/ reviewer（复核员）",
        }
        for path, ops in schema.get("paths", {}).items():
            if path.startswith("/api/"):
                for op in ops.values():
                    if isinstance(op, dict):
                        op.setdefault("security", [{"LocalUser": []}])
        app.openapi_schema = schema
        return schema

    app.openapi = custom
    return app
