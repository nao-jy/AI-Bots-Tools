import unittest
from unittest.mock import patch

import httpx

import server


class SearchWebTest(unittest.IsolatedAsyncioTestCase):
    async def test_context_schema_is_empty(self):
        app = server.mcp.streamable_http_app(json_response=True)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost:8001"
            ) as client:
                response = await client.get("/context-schema")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"type": "object", "properties": {}, "additionalProperties": False},
        )

    async def test_schema_and_results_match_existing_search(self):
        tool = (await server.mcp.list_tools())[0]
        fields = tool.input_schema["properties"]
        self.assertEqual(set(fields), {"query", "maxResults"})
        self.assertEqual(fields["maxResults"]["default"], 5)
        self.assertEqual(fields["maxResults"]["maximum"], 10)

        def respond(request):
            self.assertEqual(request.url.params["q"], "example")
            self.assertEqual(request.url.params["format"], "json")
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": str(i),
                            "url": f"https://example.com/{i}",
                            "content": "text",
                        }
                        for i in range(7)
                    ]
                },
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch.object(server.httpx, "AsyncClient", return_value=client):
            result = await server.search_web("example")
        self.assertEqual(len(result["results"]), 5)
        self.assertEqual(
            result["results"][0],
            {"title": "0", "url": "https://example.com/0", "snippet": "text"},
        )

    async def test_http_error_is_returned_to_the_model(self):
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(503))
        )
        with patch.object(server.httpx, "AsyncClient", return_value=client):
            result = await server.search_web("example", maxResults=2)
        self.assertIn("503", result["error"])


if __name__ == "__main__":
    unittest.main()
