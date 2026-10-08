"""Proof: an ADK agent on Claude whose only 'key' is a capability token, talking to a stub gate."""
import asyncio, json, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from anthropic import AsyncAnthropic
from google.adk.agents import LlmAgent, SequentialAgent
from google.adk.models.anthropic_llm import AnthropicLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

seen = []
class Gate(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        seen.append({"path": self.path, "key": self.headers.get("x-api-key"),
                     "keys": sorted(body), "hdr": sorted(k for k in self.headers.keys() if k.lower().startswith(("anthropic","traceparent"))), "model": body["model"], "tools": [t["name"] for t in body.get("tools", [])]})
        if body.get("tools") and not any(m["role"] == "user" and isinstance(m["content"], list)
                                         and any(c.get("type") == "tool_result" for c in m["content"]) for m in body["messages"]):
            content = [{"type": "tool_use", "id": "toolu_1", "name": "request_publish_post", "input": {"slot": 3}}]
            stop = "tool_use"
        else:
            content = [{"type": "text", "text": "done: " + body["model"]}]; stop = "end_turn"
        out = {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "content": content,
               "stop_reason": stop, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5}}
        data = json.dumps(out).encode()
        self.send_response(200); self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def log_message(self, *a): pass

srv = HTTPServer(("127.0.0.1", 8799), Gate); threading.Thread(target=srv.serve_forever, daemon=True).start()

def claude(model, token):
    return AnthropicLlm(model=model, client=AsyncAnthropic(base_url="http://127.0.0.1:8799/llm", api_key=token))

calls = []
def request_publish_post(slot: int) -> dict:
    """Ask the Action Gate to publish post `slot`."""
    calls.append(slot); return {"status": "pending_approval", "action_id": "act_x"}

strategist = LlmAgent(name="strategist", model=claude("claude-opus-5-5", "tok_strategist"),
                      instruction="Write the brand doc.", output_key="brand_doc")
marketer = LlmAgent(name="marketer", model=claude("claude-sonnet-5-5", "tok_marketer"),
                    instruction="Brand doc: {brand_doc}. Publish post 3.", tools=[request_publish_post])
crew = SequentialAgent(name="crew", sub_agents=[strategist, marketer])

async def main():
    ss = InMemorySessionService(); r = Runner(agent=crew, app_name="pitcrew", session_service=ss)
    await ss.create_session(app_name="pitcrew", user_id="owner", session_id="run_1")
    async for e in r.run_async(user_id="owner", session_id="run_1",
                               new_message=types.Content(role="user", parts=[types.Part(text="launch")])):
        pass
    s = await ss.get_session(app_name="pitcrew", user_id="owner", session_id="run_1")
    print("state.brand_doc =", s.state.get("brand_doc"))
    print("tool calls     =", calls)
    for x in seen: print(x)
asyncio.run(main())
