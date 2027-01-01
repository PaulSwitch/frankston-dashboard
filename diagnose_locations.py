
import json
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

# Frankston Dashboard - ViewJobs API diagnostic

API_URL = "https://www.viewjobs.com.au/api/mcp"
TIMEZONE = ZoneInfo("Australia/Melbourne")

session_id = None
protocol = None
request_id = 0


def log(message):
    timestamp = datetime.now(TIMEZONE).strftime("%H:%M:%S")
    print(f"[{timestamp}] {message}", flush=True)


def rpc_request(payload):

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream"
    }

    if session_id:
        headers["Mcp-Session-Id"] = session_id

    if protocol:
        headers["MCP-Protocol-Version"] = protocol

    request = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST"
    )

    with urllib.request.urlopen(request, timeout=60) as response:
        body = response.read().decode("utf-8")
        content_type = response.headers.get("Content-Type", "")
        returned_session = response.headers.get("Mcp-Session-Id")

    if not body.strip():
        return {}, returned_session

    if "text/event-stream" in content_type:
        messages = []

        for line in body.splitlines():
            if line.startswith("data:"):
                try:
                    messages.append(
                        json.loads(line[5:].strip())
                    )
                except json.JSONDecodeError:
                    pass

        if not messages:
            raise RuntimeError("Empty MCP response")

        return messages[-1], returned_session

    return json.loads(body), returned_session


def main():

    global session_id, protocol, request_id

    log("Starting ViewJobs diagnostic")

    # 1. Connect to ViewJobs

    request_id = 1

    response, session_id = rpc_request({
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {
                "name": "frankston-dashboard-diagnostic",
                "version": "1.0"
            }
        }
    })

    if response.get("error"):
        raise RuntimeError(str(response["error"]))

    protocol = response.get(
        "result", {}
    ).get("protocolVersion", "2025-03-26")

    log("Connected to ViewJobs")
    log("Protocol: " + protocol)

    # 2. Send initialized notification

    rpc_request({
        "jsonrpc": "2.0",
        "method": "notifications/initialized"
    })

    # 3. Discover available tools

    request_id += 1

    response, _ = rpc_request({
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/list",
        "params": {}
    })

    if response.get("error"):
        raise RuntimeError(str(response["error"]))

    tools = response.get(
        "result", {}
    ).get("tools", [])

    log(f"Discovered {len(tools)} tools")

    wanted = {
        "list_places",
        "list_roles",
        "search_jobs",
        "get_job"
    }

    print("\n" + "=" * 60)
    print("VIEWJOBS TOOL DEFINITIONS")
    print("=" * 60)

    for tool in tools:

        if tool.get("name") not in wanted:
            continue

        print("\nTOOL:", tool.get("name"))
        print("DESCRIPTION:")
        print(tool.get("description", "Not supplied"))

        print("\nARGUMENT SCHEMA:")

        print(json.dumps(
            tool.get("inputSchema", {}),
            indent=2,
            ensure_ascii=False
        ))

        print("-" * 60)

    # 4. Confirm required tools exist

    available = {
        tool.get("name") for tool in tools
    }

    for name in sorted(wanted):
        log(
            name + ": "
            + ("AVAILABLE" if name in available else "NOT FOUND")
        )

    # 5. Save diagnostic output

    with open("viewjobs_tools.json", "w", encoding="utf-8") as file:
        json.dump(
            tools,
            file,
            indent=2,
            ensure_ascii=False
        )

    log("Saved tool definitions to viewjobs_tools.json")
    log("Diagnostic completed successfully")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        log("DIAGNOSTIC FAILED: " + str(error))
        raise
