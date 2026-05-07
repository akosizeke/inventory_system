INDUSTRY_CONFIGS = {
    "retail": {
        "industry": "retail",
        "display_name": "Retail",
        "required_fields": ["category"],
        "optional_fields": ["brand", "supplier", "location"],
        "reorder_threshold": 10,
        "forecast_days": 7,
    },
    "hospital": {
        "industry": "hospital",
        "display_name": "Hospital",
        "required_fields": ["department", "batch_number"],
        "optional_fields": ["expiry_date", "manufacturer", "storage"],
        "reorder_threshold": 20,
        "forecast_days": 7,
    },
    "warehouse": {
        "industry": "warehouse",
        "display_name": "Warehouse",
        "required_fields": ["location"],
        "optional_fields": ["zone", "bin", "supplier"],
        "reorder_threshold": 25,
        "forecast_days": 7,
    },
    "school": {
        "industry": "school",
        "display_name": "School",
        "required_fields": ["department"],
        "optional_fields": ["room", "custodian", "category"],
        "reorder_threshold": 8,
        "forecast_days": 7,
    },
    "farm": {
        "industry": "farm",
        "display_name": "Farm",
        "required_fields": ["category"],
        "optional_fields": ["crop_type", "livestock_type", "supplier", "harvest_date", "expiry_date"],
        "reorder_threshold": 12,
        "forecast_days": 7,
    },
    "manufacturing": {
        "industry": "manufacturing",
        "display_name": "Manufacturing",
        "required_fields": ["part_number"],
        "optional_fields": ["machine", "supplier", "lead_time_days", "bom"],
        "reorder_threshold": 15,
        "forecast_days": 7,
    },
    "it_assets": {
        "industry": "it_assets",
        "display_name": "IT Assets",
        "required_fields": ["asset_type"],
        "optional_fields": ["serial_number", "assigned_to", "department", "warranty_end"],
        "reorder_threshold": 5,
        "forecast_days": 7,
    },
    "e_commerce": {
        "industry": "e_commerce",
        "display_name": "E-Commerce",
        "required_fields": ["category"],
        "optional_fields": ["platform", "brand", "supplier", "location"],
        "reorder_threshold": 18,
        "forecast_days": 7,
    },
}

DEFAULT_INDUSTRY = "retail"

DEFAULT_USERS = [
    {"username": "admin", "role": "admin", "password": "admin123"},
    {"username": "staff", "role": "staff", "password": "staff123"},
    {"username": "manager", "role": "manager", "password": "manager123"},
    {"username": "viewer", "role": "viewer", "password": "viewer123"},
]

ROLE_PERMISSIONS = {
    "admin": {"add", "edit", "delete", "sell", "request", "approve", "release", "view"},
    "manager": {"add", "edit", "sell", "request", "approve", "release", "view"},
    "staff": {"add", "sell", "request", "view"},
    "viewer": {"view"},
}

WORKFLOW_CONFIG = {
    "stock_request": ["PENDING", "APPROVED", "RELEASED"],
}

INDUSTRY_ALIASES = {
    "healthcare": "hospital",
    "medical": "hospital",
    "it assets": "it_assets",
    "it-assets": "it_assets",
    "it_asset": "it_assets",
    "it asset": "it_assets",
    "e-commerce": "e_commerce",
    "ecommerce": "e_commerce",
    "e commerce": "e_commerce",
}


def normalize_industry(industry):
    key = str(industry or DEFAULT_INDUSTRY).strip().lower().replace("-", "_").replace(" ", "_")
    alias_key = str(industry or "").strip().lower()
    return INDUSTRY_ALIASES.get(alias_key, key)


def get_industry_config(industry):
    key = normalize_industry(industry)
    return INDUSTRY_CONFIGS.get(key, INDUSTRY_CONFIGS[DEFAULT_INDUSTRY])


def industry_choices():
    return [
        {"key": key, "label": config["display_name"]}
        for key, config in INDUSTRY_CONFIGS.items()
    ]


def industry_label(industry):
    return get_industry_config(industry)["display_name"]


def role_can(role, permission):
    return permission in ROLE_PERMISSIONS.get(role, set())


def all_attribute_fields():
    fields = []
    for config in INDUSTRY_CONFIGS.values():
        for field in config["required_fields"] + config["optional_fields"]:
            if field not in fields:
                fields.append(field)
    return fields
