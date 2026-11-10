"""King of Time MCP tools. Each request supplies its own API token."""

import calendar
import logging
import os
import unicodedata
from typing import Annotated, Any

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.responses import JSONResponse
from common.credentials import get_tool_context

API_BASE_URL = "https://api.kingtime.jp/v1.0"
ALLOWED_ORIGIN = os.environ.get("MCP_ALLOWED_ORIGIN", "http://localhost:8081")
logging.getLogger("httpx").setLevel(logging.WARNING)
mcp = MCPServer("king-of-time")

EmployeeKey = Annotated[
    str, Field(min_length=1, description="従業員検索結果の識別キー")
]
YearMonth = Annotated[
    str, Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$", description="対象年月（YYYY-MM）")
]
EmployeeName = Annotated[str, Field(min_length=1, description="検索する従業員名")]
_DROP = object()


class ToolContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    apiKey: Annotated[
        str,
        Field(
            min_length=1,
            title="King of Time APIキー",
            json_schema_extra={"writeOnly": True},
        ),
    ]


@mcp.custom_route("/context-schema", methods=["GET"])
async def context_schema(request):
    return JSONResponse(ToolContext.model_json_schema())


def _authorization(ctx: Context) -> str:
    try:
        context = ToolContext.model_validate(get_tool_context(ctx))
    except ValidationError:
        raise ValueError("Valid King of Time context is required.") from None
    if not context.apiKey.strip():
        raise ValueError("King of Time API key must not be empty.")
    return f"Bearer {context.apiKey.strip()}"


async def _get_api_data(
    ctx: Context, path: str, parameters: dict[str, str] | None = None
) -> Any:
    headers = {"Accept": "application/json", "Authorization": _authorization(ctx)}
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.get(
            f"{API_BASE_URL}/{path.lstrip('/')}", params=parameters, headers=headers
        )
    try:
        data = response.json()
    except ValueError:
        if not response.is_success:
            raise ValueError(
                f"King of Time API request failed (HTTP {response.status_code})."
            ) from None
        raise ValueError(
            f"King of Time API returned invalid JSON (HTTP {response.status_code})."
        ) from None
    if not response.is_success:
        message = ""
        if isinstance(data, dict) and isinstance(data.get("errors"), list):
            message = next(
                (e.get("message", "") for e in data["errors"] if isinstance(e, dict)),
                "",
            )
        raise ValueError(
            f"King of Time API request failed (HTTP {response.status_code}): {message}"
        )
    return data


def _month_range(year_month: str) -> dict[str, str]:
    year, month = map(int, year_month.split("-"))
    return {
        "start": f"{year_month}-01",
        "end": f"{year_month}-{calendar.monthrange(year, month)[1]:02d}",
    }


def _filter_employee(value: Any, employee_key: str) -> Any:
    if isinstance(value, list):
        return [
            item
            for value_item in value
            if (item := _filter_employee(value_item, employee_key)) is not _DROP
        ]
    if not isinstance(value, dict):
        return value
    if (
        isinstance(value.get("employeeKey"), str)
        and value["employeeKey"] != employee_key
    ):
        return _DROP
    return {
        key: item
        for key, v in value.items()
        if (item := _filter_employee(v, employee_key)) is not _DROP
    }


def _readable(value: Any) -> Any:
    if value == "no_selected":
        return "未選択"
    if isinstance(value, list):
        return [_readable(v) for v in value]
    if isinstance(value, dict):
        return {key: _readable(v) for key, v in value.items()}
    return value


def _normalize(name: str) -> str:
    return "".join(unicodedata.normalize("NFKC", name).split()).lower()


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


async def _employee_month(
    ctx: Context,
    employee_key: str,
    year_month: str,
    path: str,
    parameters: dict[str, str] | None = None,
) -> dict:
    try:
        data = _filter_employee(
            await _get_api_data(ctx, path, parameters), employee_key
        )
        return {
            "employeeKey": employee_key,
            "yearMonth": year_month,
            "data": _readable(None if data is _DROP else data),
        }
    except (ValueError, httpx.RequestError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="searchKingOfTimeEmployees")
async def search_employees(
    ctx: Context, employeeName: EmployeeName, yearMonth: YearMonth
) -> dict:
    """対象年月の従業員を名前で検索します。同姓同名の場合は識別キーを確認してください。"""
    try:
        name = employeeName.strip()
        if not name:
            raise ValueError("Employee name must not be empty.")
        data = await _get_api_data(
            ctx, "/employees", {"date": f"{yearMonth}-01", "includeResigner": "true"}
        )
        employees = (
            data
            if isinstance(data, list)
            else data.get("employees") if isinstance(data, dict) else None
        )
        if not isinstance(employees, list):
            raise ValueError("King of Time API returned an unexpected employee list.")
        matches = []
        for employee in employees:
            if not isinstance(employee, dict):
                continue
            last_name = _text(employee.get("lastName"))
            first_name = _text(employee.get("firstName"))
            if _normalize(name) not in _normalize(last_name + first_name):
                continue
            if not isinstance(employee.get("employeeKey"), str):
                raise ValueError(
                    "The King of Time employee record has no employee identifier."
                )
            matches.append(
                {
                    "employeeKey": employee["employeeKey"],
                    "employeeCode": (
                        employee.get("code")
                        if isinstance(employee.get("code"), str)
                        else None
                    ),
                    "name": f"{last_name} {first_name}".strip(),
                    "division": (
                        employee.get("divisionName")
                        if isinstance(employee.get("divisionName"), str)
                        else None
                    ),
                    "employmentType": (
                        employee.get("typeName")
                        if isinstance(employee.get("typeName"), str)
                        else None
                    ),
                }
            )
        return {
            "yearMonth": yearMonth,
            "matches": matches,
            "sameNameCandidates": len({_normalize(m["name"]) for m in matches})
            < len(matches),
        }
    except (ValueError, httpx.RequestError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="getKingOfTimeDailyAttendance")
async def daily_attendance(
    ctx: Context, employeeKey: EmployeeKey, yearMonth: YearMonth
) -> dict:
    """指定従業員の月の日別勤怠を取得します。先に従業員名検索でemployeeKeyを確認してください。"""
    return await _employee_month(
        ctx, employeeKey, yearMonth, "/daily-workings", _month_range(yearMonth)
    )


@mcp.tool(name="getKingOfTimeDailyTimeRecords")
async def daily_time_records(
    ctx: Context, employeeKey: EmployeeKey, yearMonth: YearMonth
) -> dict:
    """指定従業員の月の日別打刻を取得します。先に従業員名検索でemployeeKeyを確認してください。"""
    return await _employee_month(
        ctx,
        employeeKey,
        yearMonth,
        "/daily-workings/timerecord",
        {"employeeKeys": employeeKey, **_month_range(yearMonth)},
    )


@mcp.tool(name="getKingOfTimeMonthlyAttendance")
async def monthly_attendance(
    ctx: Context, employeeKey: EmployeeKey, yearMonth: YearMonth
) -> dict:
    """指定従業員の月別勤怠を取得します。先に従業員名検索でemployeeKeyを確認してください。"""
    return await _employee_month(
        ctx, employeeKey, yearMonth, f"/monthly-workings/{yearMonth}"
    )


@mcp.tool(name="getKingOfTimeDailySchedules")
async def daily_schedules(
    ctx: Context, employeeKey: EmployeeKey, yearMonth: YearMonth
) -> dict:
    """指定従業員の月の日別スケジュールを取得します。先に従業員名検索でemployeeKeyを確認してください。"""
    return await _employee_month(
        ctx, employeeKey, yearMonth, "/daily-schedules", _month_range(yearMonth)
    )


@mcp.tool(name="listKingOfTimeHolidayTypes")
async def holiday_types(ctx: Context) -> Any:
    """King of Timeに登録されている休暇区分コードと名称を一覧します。"""
    try:
        data = await _get_api_data(ctx, "/holiday-types")
        if not isinstance(data, list):
            raise ValueError("King of Time API returned an unexpected leave type list.")
        return _readable(data)
    except (ValueError, httpx.RequestError) as exc:
        return {"error": str(exc)}


if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host="0.0.0.0",
        port=8003,
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["localhost:8003"],
            allowed_origins=[ALLOWED_ORIGIN],
        ),
    )
