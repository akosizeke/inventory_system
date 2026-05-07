from contextlib import asynccontextmanager
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .ai import InventoryAI
from .config import (
    INDUSTRY_CONFIGS,
    all_attribute_fields,
    get_industry_config,
    industry_choices,
    industry_label,
    normalize_industry,
    role_can,
)
from .database import Database
from .models import InventorySystem


database = Database()
inventory_system = InventorySystem(database)
inventory_ai = InventoryAI(database)


@asynccontextmanager
async def lifespan(app):
    database.init_db()
    yield


app = FastAPI(title="AI-Enabled Dynamic Inventory Management System", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="app/static"), name="static")
templates = Jinja2Templates(directory="app/templates")
templates.env.filters["urlquote"] = lambda value: quote(str(value), safe="")

SESSION_COOKIE = "inventory_session"
SESSION_SECONDS = 8 * 60 * 60
SECRET_FILE = Path(__file__).resolve().parent / ".secret_key"
SKU_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")


def load_secret_key():
    env_secret = os.environ.get("INVENTORY_SECRET_KEY")
    if env_secret:
        return env_secret
    if SECRET_FILE.exists():
        return SECRET_FILE.read_text(encoding="utf-8").strip()
    generated_secret = secrets.token_urlsafe(48)
    SECRET_FILE.write_text(generated_secret, encoding="utf-8")
    return generated_secret


SECRET_KEY = load_secret_key()


def form_redirect(path, message=None, error=None):
    if error:
        path = f"{path}?error={quote(str(error))}"
    elif message:
        path = f"{path}?message={quote(str(message))}"
    return RedirectResponse(path, status_code=303)


def b64encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64decode(data):
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + padding).encode("ascii"))


def sign_value(value):
    return hmac.new(SECRET_KEY.encode("utf-8"), value.encode("ascii"), hashlib.sha256).hexdigest()


def make_session(username):
    payload = {
        "username": username,
        "csrf": secrets.token_urlsafe(24),
        "expires": int(time.time()) + SESSION_SECONDS,
    }
    encoded = b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    return f"{encoded}.{sign_value(encoded)}"


def read_session(request):
    value = request.cookies.get(SESSION_COOKIE)
    if not value or "." not in value:
        return None
    encoded, signature = value.rsplit(".", 1)
    if not hmac.compare_digest(signature, sign_value(encoded)):
        return None
    try:
        payload = json.loads(b64decode(encoded))
    except (ValueError, json.JSONDecodeError):
        return None
    if int(payload.get("expires", 0)) < int(time.time()):
        return None
    return payload


def session_user(request):
    session = read_session(request)
    if not session:
        return None
    user = database.get_user(session.get("username"))
    if not user:
        return None
    return {"username": user["username"], "role": user["role"], "csrf": session["csrf"]}


def require_permission(request, permission):
    user = session_user(request)
    if not user:
        raise PermissionError("Please log in first.")
    if not role_can(user["role"], permission):
        raise PermissionError(f"{user['username']} is not allowed to perform this action.")
    return user


def verify_csrf(request, payload):
    user = session_user(request)
    token = clean_text(payload.get("csrf_token")) or clean_text(request.headers.get("x-csrf-token"))
    if not user or not token or not hmac.compare_digest(token, user["csrf"]):
        raise PermissionError("Invalid or missing CSRF token.")


async def request_payload(request):
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        return await request.json(), False
    form = await request.form()
    return dict(form), True


def parse_quantity(value, field_name="quantity"):
    try:
        quantity = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be a whole number.")
    if quantity < 0:
        raise ValueError(f"{field_name} cannot be negative.")
    return quantity


def clean_text(value):
    return str(value or "").strip()


def item_payload(payload):
    sku = clean_text(payload.get("sku"))
    name = clean_text(payload.get("name"))
    industry = normalize_industry(payload.get("industry"))
    quantity = parse_quantity(payload.get("quantity"))

    if not sku:
        raise ValueError("SKU is required.")
    if not SKU_PATTERN.match(sku):
        raise ValueError("SKU may contain only letters, numbers, dots, underscores, and hyphens.")
    if not name:
        raise ValueError("Name is required.")
    if industry not in INDUSTRY_CONFIGS:
        raise ValueError("Industry is not supported.")

    config = get_industry_config(industry)
    attributes = {}
    missing = []

    for field in config["required_fields"]:
        value = clean_text(payload.get(field))
        if not value:
            missing.append(field.replace("_", " ").title())
        else:
            attributes[field] = value

    for field in config["optional_fields"]:
        value = clean_text(payload.get(field))
        if value:
            attributes[field] = value

    if missing:
        raise ValueError(f"Missing required fields: {', '.join(missing)}.")

    return sku, name, industry, quantity, attributes


def template_context(request, **extra):
    user = session_user(request)
    context = {
        "request": request,
        "industry_configs": INDUSTRY_CONFIGS,
        "industry_choices": industry_choices(),
        "all_attribute_fields": all_attribute_fields(),
        "industry_label": industry_label,
        "users": database.list_users(),
        "auth_user": user,
        "csrf_token": user["csrf"] if user else "",
        "message": request.query_params.get("message"),
        "error": request.query_params.get("error"),
    }
    context.update(extra)
    return context


def not_found(detail="Item not found."):
    raise HTTPException(status_code=404, detail=detail)


def report_data():
    items = inventory_system.get_stock_report()
    low_stock = [item for item in items if item["status"] == "LOW"]
    recommendations = []
    for item in database.list_items():
        recommendation = inventory_ai.recommend_reorder(item["sku"])
        if recommendation:
            recommendations.append(recommendation)

    return {
        "items": items,
        "low_stock": low_stock,
        "recommendations": recommendations,
        "reorder_items": [
            item for item in recommendations if item["recommendation"] == "REORDER"
        ],
        "stockout_risk": [
            item for item in recommendations
            if item["current_stock"] - item["predicted_demand"] <= 0
        ],
        "anomalies": inventory_ai.detect_anomalies(),
        "optimization": inventory_ai.optimize_stock(),
        "expired_items": database.expiry_report(days=0),
        "expiring_items": database.expiry_report(days=30),
        "fast_moving": database.fast_moving_items(days=30),
    }


def natural_language_result(query):
    normalized = query.lower()
    reports = report_data()

    if any(term in normalized for term in ["out of stock", "mauubos", "next week"]):
        return {
            "topic": "Forecasted Stockout Risk",
            "answer": f"{len(reports['stockout_risk'])} item(s) may run out based on forecast.",
            "columns": ["sku", "name", "current_stock", "predicted_demand", "suggested_order_qty"],
            "rows": reports["stockout_risk"],
        }
    if any(term in normalized for term in ["low stock", "mababa", "kulang"]):
        return {
            "topic": "Low Stock",
            "answer": f"{len(reports['low_stock'])} item(s) are currently low stock.",
            "columns": ["sku", "name", "quantity", "status"],
            "rows": reports["low_stock"],
        }
    if any(term in normalized for term in ["reorder", "order", "bumili"]):
        return {
            "topic": "Reorder",
            "answer": f"{len(reports['reorder_items'])} item(s) need reorder.",
            "columns": ["sku", "name", "current_stock", "predicted_demand", "suggested_order_qty"],
            "rows": reports["reorder_items"],
        }
    if any(term in normalized for term in ["expire", "expired", "expiry", "expiring"]):
        return {
            "topic": "Expiry",
            "answer": f"{len(reports['expiring_items'])} item(s) are expired or expiring within 30 days.",
            "columns": ["sku", "name", "quantity", "expiry_date", "expiry_status"],
            "rows": reports["expiring_items"],
        }
    if any(term in normalized for term in ["fast", "moving", "mabilis", "popular"]):
        return {
            "topic": "Fast Moving",
            "answer": f"{len(reports['fast_moving'])} fast-moving item(s) found in the last 30 days.",
            "columns": ["sku", "name", "units_sold", "sale_count"],
            "rows": reports["fast_moving"],
        }
    if any(term in normalized for term in ["anomaly", "unusual", "kakaiba", "spike"]):
        return {
            "topic": "Anomalies",
            "answer": f"{len(reports['anomalies'])} anomaly item/date record(s) found.",
            "columns": ["sku", "name", "date", "units_sold", "normal_daily_sales", "reason"],
            "rows": reports["anomalies"],
        }
    if any(term in normalized for term in ["optimize", "optimization", "sobra", "balance"]):
        return {
            "topic": "Optimization",
            "answer": f"{len(reports['optimization'])} optimization suggestion(s) generated.",
            "columns": ["sku", "name", "current_stock", "optimal_stock", "action", "adjustment"],
            "rows": reports["optimization"],
        }

    return {
        "topic": "Summary",
        "answer": (
            f"{len(reports['items'])} total item(s), "
            f"{len(reports['low_stock'])} low stock, "
            f"{len(reports['reorder_items'])} reorder recommendation(s)."
        ),
        "columns": ["sku", "name", "quantity", "status"],
        "rows": reports["items"],
    }


@app.get("/login")
async def login_page(request: Request):
    return templates.TemplateResponse("login.html", template_context(request))


@app.post("/login")
async def login(request: Request):
    payload, is_form = await request_payload(request)
    username = clean_text(payload.get("username"))
    password = clean_text(payload.get("password"))
    user = database.authenticate_user(username, password)
    if not user:
        if is_form:
            return form_redirect("/login", error="Invalid username or password.")
        raise HTTPException(status_code=401, detail="Invalid username or password.")

    if is_form:
        response = form_redirect("/", message="Logged in.")
    else:
        response = JSONResponse({"status": "success", "user": user})
    response.set_cookie(
        SESSION_COOKIE,
        make_session(user["username"]),
        httponly=True,
        samesite="lax",
        max_age=SESSION_SECONDS,
    )
    return response


@app.get("/logout")
async def logout():
    response = form_redirect("/login", message="Logged out.")
    response.delete_cookie(SESSION_COOKIE)
    return response


@app.get("/")
async def dashboard(request: Request):
    items = inventory_system.get_stock_report()
    context = template_context(
        request,
        items=items,
        total_items=len(items),
        low_stock_count=sum(1 for item in items if item["status"] == "LOW"),
        total_transactions=database.count_transactions(),
    )
    return templates.TemplateResponse("dashboard.html", context)


@app.get("/inventory")
async def inventory_page(request: Request):
    context = template_context(
        request,
        items=inventory_system.get_stock_report(),
        edit_item=None,
    )
    return templates.TemplateResponse("inventory.html", context)


@app.get("/inventory/edit/{sku}")
async def edit_inventory_page(sku: str, request: Request):
    item = database.get_item_by_sku(sku, include_history=False)
    if not item:
        not_found()
    context = template_context(
        request,
        items=inventory_system.get_stock_report(),
        edit_item=item,
    )
    return templates.TemplateResponse("inventory.html", context)


@app.get("/ai")
async def ai_page(request: Request):
    recommendations = []
    for item in database.list_items():
        recommendation = inventory_ai.recommend_reorder(item["sku"])
        if recommendation:
            recommendations.append(recommendation)

    context = template_context(request, recommendations=recommendations)
    return templates.TemplateResponse("ai.html", context)


@app.get("/workflow")
async def workflow_page(request: Request):
    context = template_context(
        request,
        items=inventory_system.get_stock_report(),
        stock_requests=database.list_stock_requests(),
    )
    return templates.TemplateResponse("workflow.html", context)


@app.get("/reports")
async def reports_page(request: Request):
    context = template_context(request, **report_data())
    return templates.TemplateResponse("reports.html", context)


@app.get("/assistant")
async def assistant_page(request: Request):
    query = request.query_params.get("query", "")
    result = natural_language_result(query) if query else None
    context = template_context(request, query=query, result=result)
    return templates.TemplateResponse("assistant.html", context)


@app.get("/audit")
async def audit_page(request: Request):
    context = template_context(request, transactions=database.list_transactions())
    return templates.TemplateResponse("audit.html", context)


@app.get("/inventory/report")
async def stock_report():
    return {"items": inventory_system.get_stock_report()}


@app.get("/inventory/audit")
async def audit_log():
    return {"transactions": database.list_transactions()}


@app.get("/inventory/reports")
async def reports_api():
    return report_data()


@app.get("/inventory/workflow")
async def workflow_api():
    return {"stock_requests": database.list_stock_requests()}


@app.get("/inventory/ai/anomalies")
async def ai_anomalies():
    return {"anomalies": inventory_ai.detect_anomalies()}


@app.get("/inventory/ai/optimization")
async def ai_optimization():
    return {"suggestions": inventory_ai.optimize_stock()}


@app.get("/inventory/ai/recommend/{sku}")
async def ai_recommendation(sku: str):
    recommendation = inventory_ai.recommend_reorder(sku)
    if not recommendation:
        not_found()
    return recommendation


@app.get("/inventory/{sku}")
async def item_details(sku: str):
    item = database.get_item_by_sku(sku)
    if not item:
        not_found()
    return item


@app.post("/inventory/add")
async def add_inventory_item(request: Request):
    payload, is_form = await request_payload(request)
    try:
        user = require_permission(request, "add")
        verify_csrf(request, payload)
        sku, name, industry, quantity, attributes = item_payload(payload)
        item = inventory_system.add_item(
            sku=sku,
            name=name,
            industry=industry,
            quantity=quantity,
            attributes=attributes,
            user=user["username"],
        )
    except (PermissionError, ValueError) as exc:
        if is_form:
            return form_redirect("/inventory", error=exc)
        raise HTTPException(status_code=400, detail=str(exc))

    if is_form:
        return form_redirect("/inventory", message="Item added.")
    return item.to_dict()


@app.post("/inventory/edit/{sku}")
async def edit_inventory_item(sku: str, request: Request):
    payload, is_form = await request_payload(request)
    try:
        user = require_permission(request, "edit")
        verify_csrf(request, payload)
        new_sku, name, industry, quantity, attributes = item_payload(payload)
        item = inventory_system.edit_item(
            old_sku=sku,
            sku=new_sku,
            name=name,
            industry=industry,
            quantity=quantity,
            attributes=attributes,
            user=user["username"],
        )
        if not item:
            not_found()
    except (PermissionError, ValueError) as exc:
        if is_form:
            return form_redirect("/inventory", error=exc)
        raise HTTPException(status_code=400, detail=str(exc))

    if is_form:
        return form_redirect("/inventory", message="Item updated.")
    return item.to_dict()


@app.post("/inventory/delete/{sku}")
async def delete_inventory_item(sku: str, request: Request):
    payload, is_form = await request_payload(request)
    try:
        user = require_permission(request, "delete")
        verify_csrf(request, payload)
        item = inventory_system.delete_item(sku=sku, user=user["username"])
    except PermissionError as exc:
        if is_form:
            return form_redirect("/inventory", error=exc)
        raise HTTPException(status_code=403, detail=str(exc))
    if not item:
        not_found()

    if is_form:
        return form_redirect("/inventory", message="Item deleted.")
    return {"deleted": sku}


@app.post("/inventory/sell")
async def sell_inventory_item(request: Request):
    payload, is_form = await request_payload(request)
    sku = clean_text(payload.get("sku"))
    try:
        user = require_permission(request, "sell")
        verify_csrf(request, payload)
        quantity = parse_quantity(payload.get("quantity"), field_name="sale quantity")
        item = inventory_system.record_sale(
            sku=sku,
            quantity=quantity,
            user=user["username"],
        )
        if not item:
            not_found()
    except (PermissionError, ValueError) as exc:
        if is_form:
            return form_redirect("/inventory", error=exc)
        raise HTTPException(status_code=400, detail=str(exc))

    if is_form:
        return form_redirect("/inventory", message="Sale recorded.")
    return item.to_dict()


@app.post("/workflow/request")
async def create_workflow_request(request: Request):
    payload, is_form = await request_payload(request)
    try:
        user = require_permission(request, "request")
        verify_csrf(request, payload)
        quantity = parse_quantity(payload.get("quantity"), field_name="requested quantity")
        if quantity <= 0:
            raise ValueError("Requested quantity must be greater than zero.")
        stock_request = database.create_stock_request(
            sku=clean_text(payload.get("sku")),
            requested_quantity=quantity,
            requested_by=user["username"],
            note=clean_text(payload.get("note")),
        )
        if not stock_request:
            not_found()
    except (PermissionError, ValueError) as exc:
        if is_form:
            return form_redirect("/workflow", error=exc)
        raise HTTPException(status_code=400, detail=str(exc))

    if is_form:
        return form_redirect("/workflow", message="Stock request created.")
    return stock_request


@app.post("/workflow/approve/{request_id}")
async def approve_workflow_request(request_id: int, request: Request):
    payload, is_form = await request_payload(request)
    try:
        user = require_permission(request, "approve")
        verify_csrf(request, payload)
        stock_request = database.approve_stock_request(request_id, approved_by=user["username"])
        if not stock_request:
            not_found("Stock request not found.")
    except (PermissionError, ValueError) as exc:
        if is_form:
            return form_redirect("/workflow", error=exc)
        raise HTTPException(status_code=400, detail=str(exc))

    if is_form:
        return form_redirect("/workflow", message="Stock request approved.")
    return stock_request


@app.post("/workflow/release/{request_id}")
async def release_workflow_request(request_id: int, request: Request):
    payload, is_form = await request_payload(request)
    try:
        user = require_permission(request, "release")
        verify_csrf(request, payload)
        stock_request = database.release_stock_request(request_id, released_by=user["username"])
        if not stock_request:
            not_found("Stock request not found.")
    except (PermissionError, ValueError) as exc:
        if is_form:
            return form_redirect("/workflow", error=exc)
        raise HTTPException(status_code=400, detail=str(exc))

    if is_form:
        return form_redirect("/workflow", message="Stock request released.")
    return stock_request
