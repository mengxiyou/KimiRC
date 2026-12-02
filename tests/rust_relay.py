"""将已有双协议模拟服务提供给真实 Rust HTTP/WS 客户端，所有连接均在回环接口。"""
import asyncio
import sys
from aiohttp import web
from test_remote import RemoteTest


class FlatGapRelay(RemoteTest):
    """2.7.2 的扁平心跳与会话摘要，模拟收到用户项后漏掉回复及结束事件。"""
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.unavailable_reads = 2

    async def handle(self, request):
        path = request.path
        if path.endswith("/status"):
            return web.json_response({"message": "Not found"}, status=404)
        if path.endswith("/sessions/s"):
            return web.json_response(dict(code=0, data=dict(id="s", activity="idle")))
        if path.endswith("/agents/main/turns"):
            items = [dict(type="user_message", item_id="u", text="demo 456")]
            if self.first_prompt.is_set():
                if self.unavailable_reads:
                    self.unavailable_reads -= 1
                    return web.json_response({"message": "Unavailable"}, status=503)
                items.append(dict(type="assistant_message", item_id="a", text="recovered answer"))
            turns = [dict(turn_id="t", ordinal=1, status="ended", items=items)] if len(items) == 2 else []
            return web.json_response(dict(code=0, data=dict(turns=turns, has_more=False)))
        if path.endswith("/ws"):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            sub = await ws.receive_json()
            assert sub["type"] == "subscribe"
            await ws.send_json(dict(type="response", request_id=sub["request_id"], code=0))
            base = dict(session_id="s", agent_id="main")
            await ws.send_json(dict(type="turns", **base, turns=[], has_more=False))
            await ws.send_json(dict(type="ping"))
            if await asyncio.wait_for(ws.receive_json(), 2) != {"type": "pong"}:
                await ws.close()
                return ws
            await self.first_prompt.wait()
            await ws.send_json(dict(type="turn.started", **base, turn=dict(turn_id="t", kind="agent")))
            await ws.send_json(dict(type="item.ended", **base, turn_id="t",
                                    item=dict(type="user_message", item_id="u", text="demo 456")))
            async for _ in ws:
                pass
            return ws
        return await super().handle(request)


async def main(scenario):
    server = FlatGapRelay() if scenario == "flat-gap" else RemoteTest()
    await server.asyncSetUp()
    server.transcript = scenario in ("transcript", "empty", "refused", "pending")
    server.legacy_protocol = scenario == "legacy"
    server.reject_legacy_subscription = scenario == "fallback"
    server.accept_subscription = scenario != "refused"
    server.empty_subscription = scenario in ("empty", "pending")
    if scenario == "pending":
        server.empty_rest["pending_interactions"] = [{"interaction_id": "synthetic-pending"}]
    if scenario == "unconfirmed":
        server.delete_result = False
    if scenario == "partial":
        server.profile_status = 503
    if scenario == "unauthorized":
        server.prompt_status = 401
    if scenario.startswith("receipt-"):
        server.prompt_state = scenario.removeprefix("receipt-")
    print(server.origin, flush=True)
    try:
        await asyncio.to_thread(sys.stdin.buffer.readline)
    finally:
        await server.asyncTearDown()
    print(sum(path.endswith("/prompts") and method == "POST" for method,path in server.calls), flush=True)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
