import json
import unittest
from unittest.mock import patch

import httpx

import server


class KingOfTimeTest(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_requests_and_per_request_credentials(self):
        seen = []

        def upstream(request):
            seen.append(
                (
                    request.url.path,
                    dict(request.url.params),
                    request.headers.get("authorization"),
                )
            )
            if request.url.path.endswith("/employees"):
                return httpx.Response(
                    200,
                    json={
                        "employees": [
                            {
                                "employeeKey": "a",
                                "lastName": "山田",
                                "firstName": "太郎",
                                "code": "1",
                            },
                            {
                                "employeeKey": "b",
                                "lastName": "山田",
                                "firstName": "太郎",
                                "code": "2",
                            },
                            {
                                "employeeKey": "c",
                                "lastName": "佐藤",
                                "firstName": "花子",
                            },
                        ]
                    },
                )
            return httpx.Response(
                200,
                json=[
                    {"employeeKey": "a", "status": "no_selected"},
                    {"employeeKey": "b", "status": "private"},
                ],
            )

        real_client = httpx.AsyncClient
        app = server.mcp.streamable_http_app(json_response=True)
        async with app.router.lifespan_context(app):
            async with real_client(
                transport=httpx.ASGITransport(app=app),
                base_url="http://localhost:8003",
                headers={
                    "Accept": "application/json, text/event-stream",
                },
            ) as client:
                init = await client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "test", "version": "1"},
                        },
                    },
                )
                self.assertEqual(init.status_code, 200, init.text)
                session = init.headers["mcp-session-id"]
                headers = {"mcp-session-id": session}
                schema_response = await client.get("/context-schema")
                self.assertEqual(schema_response.status_code, 200)
                self.assertEqual(schema_response.json()["required"], ["apiKey"])
                await client.post(
                    "/mcp",
                    headers=headers,
                    json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                )
                listing = await client.post(
                    "/mcp",
                    headers=headers,
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                )
                tools = listing.json()["result"]["tools"]
                self.assertEqual(len(tools), 6)
                self.assertNotIn("ctx", tools[0]["inputSchema"]["properties"])

                async def call(name, arguments, token):
                    with patch.object(
                        server.httpx,
                        "AsyncClient",
                        side_effect=lambda **kwargs: real_client(
                            transport=httpx.MockTransport(upstream), **kwargs
                        ),
                    ):
                        response = await client.post(
                            "/mcp",
                            headers=headers,
                            json={
                                "jsonrpc": "2.0",
                                "id": 3,
                                "method": "tools/call",
                                "params": {
                                    "name": name,
                                    "arguments": arguments,
                                    "_meta": {"bot_manager/context": {"apiKey": token}},
                                },
                            },
                        )
                    self.assertEqual(response.status_code, 200, response.text)
                    result = response.json()["result"]
                    self.assertFalse(result.get("isError"), result)
                    return result.get("structuredContent") or json.loads(
                        result["content"][0]["text"]
                    )

                result = await call(
                    "searchKingOfTimeEmployees",
                    {"employeeName": "山田　太郎", "yearMonth": "2024-02"},
                    "token-one",
                )
                self.assertEqual(len(result["matches"]), 2)
                self.assertTrue(result["sameNameCandidates"])
                result = await call(
                    "getKingOfTimeDailyTimeRecords",
                    {"employeeKey": "a", "yearMonth": "2024-02"},
                    "token-two",
                )
                self.assertEqual(
                    result["data"], [{"employeeKey": "a", "status": "未選択"}]
                )
                self.assertEqual(
                    seen[0],
                    (
                        "/v1.0/employees",
                        {"date": "2024-02-01", "includeResigner": "true"},
                        "Bearer token-one",
                    ),
                )
                self.assertEqual(
                    seen[1],
                    (
                        "/v1.0/daily-workings/timerecord",
                        {
                            "employeeKeys": "a",
                            "start": "2024-02-01",
                            "end": "2024-02-29",
                        },
                        "Bearer token-two",
                    ),
                )

                missing = await client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {
                            "name": "listKingOfTimeHolidayTypes",
                            "arguments": {},
                        },
                    },
                )
                self.assertIn("context is required", missing.text)
                self.assertEqual(len(seen), 2)

                malformed = await client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 6,
                        "method": "tools/call",
                        "params": {
                            "name": "listKingOfTimeHolidayTypes",
                            "arguments": {},
                            "_meta": {"bot_manager/context": {"apiKey": 123}},
                        },
                    },
                )
                self.assertIn("context is required", malformed.text)
                self.assertEqual(len(seen), 2)

                invalid = await client.post(
                    "/mcp",
                    headers={**headers, "Authorization": "Bearer token-one"},
                    json={
                        "jsonrpc": "2.0",
                        "id": 5,
                        "method": "tools/call",
                        "params": {
                            "name": "getKingOfTimeMonthlyAttendance",
                            "arguments": {"employeeKey": "a", "yearMonth": "2024-13"},
                        },
                    },
                )
                self.assertTrue(invalid.json()["result"]["isError"])
                self.assertEqual(len(seen), 2)

    async def test_month_tools_paths_and_errors(self):
        self.assertEqual(server._month_range("2023-02")["end"], "2023-02-28")
        self.assertEqual(
            server._filter_employee({"employeeKey": "other"}, "a"), server._DROP
        )
        for name, expected_path, expected_params in [
            (
                "daily_attendance",
                "/daily-workings",
                {"start": "2024-02-01", "end": "2024-02-29"},
            ),
            ("monthly_attendance", "/monthly-workings/2024-02", None),
            (
                "daily_schedules",
                "/daily-schedules",
                {"start": "2024-02-01", "end": "2024-02-29"},
            ),
        ]:
            with self.subTest(name=name), patch.object(
                server, "_get_api_data", return_value=[]
            ) as get:
                result = await getattr(server, name)(None, "a", "2024-02")
                get.assert_awaited_once_with(None, expected_path, expected_params)
                self.assertEqual(result["data"], [])

        with patch.object(
            server, "_get_api_data", return_value=[{"name": "no_selected"}]
        ):
            self.assertEqual(await server.holiday_types(None), [{"name": "未選択"}])
        with patch.object(server, "_get_api_data", side_effect=ValueError("HTTP 401")):
            self.assertIn("401", (await server.holiday_types(None))["error"])


if __name__ == "__main__":
    unittest.main()
