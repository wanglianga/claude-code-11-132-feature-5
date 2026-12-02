"""Fictional registration sample: household assistive-device registry."""
import uuid

HOUSEHOLD_FORM_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")

HOUSEHOLD_FIELDS = [
    {
        "id": "carry_device",
        "label": "是否携带设备",
        "position": 0,
        "type": "boolean",
        "required": True,
        "condition": None,
    },
    {
        "id": "device_no",
        "label": "设备编号",
        "position": 1,
        "type": "text",
        "required": True,
        "testDomain": ["D-100", "D-200"],
        "condition": {"kind": "equals", "fieldId": "carry_device", "operand": True},
    },
    {
        "id": "device_kind",
        "label": "设备类别",
        "position": 2,
        "type": "single_select",
        "required": True,
        "condition": {"kind": "equals", "fieldId": "carry_device", "operand": True},
        "options": [
            {"value": "wheelchair", "label": "轮椅"},
            {"value": "walker", "label": "助行器"},
            {"value": "other", "label": "其他"},
        ],
    },
    {
        "id": "quantity",
        "label": "设备数量",
        "position": 3,
        "type": "decimal",
        "required": False,
        "scale": 0,
        "testDomain": ["0", "1", "2"],
        "bounds": {"min": "0", "max": "5"},
        "condition": None,
    },
    {
        "id": "subsidy_amount",
        "label": "申请补贴金额（元，两位小数）",
        "position": 4,
        "type": "decimal",
        "required": False,
        "scale": 2,
        "testDomain": ["0.10", "12.34"],
        "condition": {"kind": "num", "fieldId": "quantity", "op": "gt", "operand": "0"},
    },
    {
        "id": "needs_delivery",
        "label": "是否需要送货上门",
        "position": 5,
        "type": "boolean",
        "required": True,
        "condition": {
            "kind": "and",
            "items": [
                {"kind": "equals", "fieldId": "carry_device", "operand": True},
                {"kind": "num", "fieldId": "quantity", "op": "ge", "operand": "1"},
            ],
        },
    },
    {
        "id": "contact_note",
        "label": "备注",
        "position": 6,
        "type": "text",
        "required": False,
        "testDomain": ["已有备注"],
        "condition": None,
    },
    {
        "id": "emergency_contact",
        "label": "紧急联系人电话（仅在不携带设备时需要）",
        "position": 7,
        "type": "text",
        "required": True,
        "testDomain": ["13800000000"],
        "condition": {
            "kind": "and",
            "items": [
                {"kind": "not", "item": {"kind": "equals", "fieldId": "carry_device", "operand": True}},
                {"kind": "isEmpty", "fieldId": "contact_note"},
            ],
        },
    },
]


def sample_definition():
    return {
        "schemaVersion": 1,
        "fields": HOUSEHOLD_FIELDS,
    }


def seed_reference_data(conn):
    """2025 fictional demo reference manifest."""
    return {
        "agency": "虚构示例登记处（非真实政务系统）",
        "noticeNo": "XJ-2026-0001",
        "items": [
            {"code": "wheelchair", "name": "标准轮椅", "unit": "台"},
            {"code": "walker", "name": "助行器", "unit": "台"},
        ],
    }
