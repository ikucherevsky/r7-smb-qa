"""Direct CDP client for CEF page targets (no browser-level socket required)."""

import json
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener


class CdpError(RuntimeError):
    pass


def targets(port):
    opener = build_opener(ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/json/list", timeout=3) as response:
        return [target for target in json.load(response) if target.get("type") == "page"]


class Page:
    def __init__(self, target, port):
        from websocket import create_connection

        url = urlsplit(target["webSocketDebuggerUrl"])
        if (url.scheme, url.hostname, url.port) != ("ws", "127.0.0.1", port):
            raise CdpError(f"Неожиданный адрес CDP: {url.geturl()}")
        self.socket = create_connection(url.geturl(), timeout=3, suppress_origin=True)
        self.sequence = 0
        self.contexts = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.socket.close()

    def call(self, method, **params):
        self.sequence += 1
        self.socket.send(json.dumps({"id": self.sequence, "method": method, "params": params}))
        while True:
            reply = json.loads(self.socket.recv())
            event = reply.get("method")
            if event == "Runtime.executionContextCreated":
                context = reply["params"]["context"]
                self.contexts[context["id"]] = context
            elif event == "Runtime.executionContextDestroyed":
                self.contexts.pop(reply["params"]["executionContextId"], None)
            elif event == "Runtime.executionContextsCleared":
                self.contexts.clear()
            if reply.get("id") == self.sequence:
                break
        if "error" in reply:
            raise CdpError(f"{method}: {reply['error']}")
        return reply["result"]

    def editor_context(self):
        self.call("Runtime.enable")
        tree = self.call("Page.getFrameTree")["frameTree"]
        pending = [tree]
        while pending:
            node = pending.pop()
            frame = node["frame"]
            if frame.get("name") == "frameEditor":
                return next((context_id for context_id, context in self.contexts.items()
                             if context.get("auxData", {}).get("frameId") == frame["id"]
                             and context["auxData"].get("isDefault")), None)
            pending.extend(node.get("childFrames", []))
        return None

    def evaluate(self, expression, context_id=None):
        params = {"contextId": context_id} if context_id is not None else {}
        result = self.call("Runtime.evaluate", expression=expression, returnByValue=True, **params)
        if "exceptionDetails" in result:
            raise CdpError(str(result["exceptionDetails"]))
        return result["result"].get("value")
