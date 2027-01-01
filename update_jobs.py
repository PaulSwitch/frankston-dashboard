
import json
import re
import urllib.request
import urllib.error
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path

# Frankston Dashboard - ViewJobs updater
# Runs twice daily through GitHub Actions.

API_URL = "https://www.viewjobs.com.au/api/mcp"
TIMEZONE = ZoneInfo("Australia/Melbourne")

LOCATIONS = [
    "Carrum Downs, Victoria",
    "Frankston, Victoria",
    "Seaford, Victoria",
    "Cranbourne, Victoria",
    "Dandenong South, Victoria"
]

SEARCH_QUERY = (
    "entry level jobs no experience required "
    "training provided trainee junior"
)

OUTPUT = Path("jobs.json")


def now():
    return datetime.now(TIMEZONE)


def rpc_request(payload, session_id=None, protocol=None):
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
        sid = response.headers.get("Mcp-Session-Id")

    if not body.strip():
        return {}, sid

    if "text/event-stream" in response.headers.get(
        "Content-Type", ""
    ):
        messages = []

        for line in body.splitlines():
            if line.startswith("data:"):
                data = line[5:].strip()
                if data:
                    try:
                        messages.append(json.loads(data))
                    except json.JSONDecodeError:
                        pass

        if not messages:
            raise RuntimeError("Empty MCP response")

        return messages[-1], sid

    return json.loads(body), sid


def connect():
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {
                "name": "frankston-dashboard",
                "version": "1.0"
            }
        }
    }

    result, session = rpc_request(initialize)

    if result.get("error"):
        raise RuntimeError(str(result["error"]))

    protocol = result.get("result", {}).get(
        "protocolVersion", "2025-03-26"
    )

    rpc_request(
        {
            "jsonrpc": "2.0",
            "method": "notifications/initialized"
        },
        session,
        protocol
    )

    return session, protocol


def call_tool(name, arguments, session, protocol):
    payload = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {
            "name": name,
            "arguments": arguments
        }
    }

    result, _ = rpc_request(payload, session, protocol)

    if result.get("error"):
        raise RuntimeError(str(result["error"]))

    result = result.get("result", {})

    if result.get("isError"):
        raise RuntimeError(str(result))

    return result


def unpack(result):
    """Extract structured data or JSON text from MCP results."""

    structured = result.get("structuredContent")

    if structured is not None:
        return structured

    for item in result.get("content", []):
        if item.get("type") == "text":
            text = item.get("text", "")
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"text": text}

    return result


def find_job_list(data):
    """Find job cards in the returned response."""

    if isinstance(data, list):
        if data and all(
            isinstance(item, dict)
            and ("title" in item or "name" in item)
            for item in data
        ):
            return data

        for item in data:
            found = find_job_list(item)
            if found:
                return found

    if isinstance(data, dict):
        for key in ("jobs", "results", "items"):
            value = data.get(key)
            if isinstance(value, list):
                return value

        for value in data.values():
            if isinstance(value, (dict, list)):
                found = find_job_list(value)
                if found:
                    return found

    return []


def get_text(value):
    if isinstance(value, str):
        return value

    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)

    return ""


def has_suitable_experience(description):
    text = description.lower()

    positive = [
        "no experience required",
        "no previous experience",
        "no prior experience",
        "experience not required",
        "experience is not required",
        "full training provided",
        "training provided",
        "on-the-job training",
        "on the job training",
        "comprehensive training",
        "entry level",
        "entry-level",
        "trainee",
        "junior position",
        "willing to train",
        "no experience necessary"
    ]

    negative = [
        "minimum 2 years experience",
        "minimum 3 years experience",
        "at least 2 years experience",
        "at least 3 years experience",
        "previous experience essential",
        "experience is essential",
        "experience required",
        "must have experience",
        "demonstrated experience required"
    ]

    if any(term in text for term in negative):
        return False

    return any(term in text for term in positive)


def get_full_job(job_id, session, protocol):
    result = call_tool(
        "get_job",
        {"id": job_id},
        session,
        protocol
    )

    return unpack(result)


def process_job(card, session, protocol):
    job_id = card.get("id")

    if not job_id:
        return None

    details = get_full_job(job_id, session, protocol)

    if not isinstance(details, dict):
        return None

    metadata = details.get("metadata", {})
    if not isinstance(metadata, dict):
        metadata = {}

    description = (
        details.get("text")
        or details.get("description")
        or metadata.get("description")
        or ""
    )

    if isinstance(description, dict):
        description = get_text(description)

    status = str(
        details.get("status", metadata.get("status", ""))
    ).lower()

    if "expired" in status or "closed" in status:
        return None

    if not has_suitable_experience(description):
        return None

    title = card.get("title", "")
    employer = (
        card.get("employer")
        or card.get("company")
        or metadata.get("company")
        or metadata.get("employer")
        or ""
    )

    location = (
        card.get("location")
        or card.get("town")
        or metadata.get("location")
        or metadata.get("town")
        or ""
    )

    url = card.get("url") or details.get("url") or ""

    if not title or not employer or not location:
        return None

    if not url.startswith("https://"):
        return None

    if "viewjobs.com.au/" not in url:
        return None

    description = re.sub(r"\s+", " ", description).strip()

    if len(description) > 450:
        description = description[:447] + "..."

    training = any(
        phrase in description.lower()
        for phrase in [
            "training provided",
            "on-the-job training",
            "on the job training",
            "full training",
            "willing to train"
        ]
    )

    pay = card.get("pay") or ""

    if not pay:
        low = metadata.get("pay_range_low")
        high = metadata.get("pay_range_high")

        if low and high:
            pay = f"${low}–${high}"
        elif low:
            pay = f"From ${low}"

    return {
        "statusLabel": (
            "Advertised · Training provided"
            if training
            else "Advertised · Entry level"
        ),
        "title": title,
        "employer": employer,
        "location": location,
        "pay": pay,
        "description": description,
        "source": "ViewJobs",
        "url": url,
        "lastChecked": now().strftime("%d %B %Y, %I:%M %p")
    }


def main():
    print("Starting Frankston vacancy update")

    session, protocol = connect()

    found = {}
    search_count = 0

    for location in LOCATIONS:
        print("Searching:", location)

        result = call_tool(
            "search_jobs",
            {
                "query": SEARCH_QUERY,
                "place": location,
                "sort": "newest",
                "page_size": 20
            },
            session,
            protocol
        )

        data = unpack(result)
        cards = find_job_list(data)

        print("Found", len(cards), "advertisements")

        for card in cards:
            job_id = card.get("id")
            if job_id:
                found[job_id] = card

        search_count += 1

    print("Unique advertisements:", len(found))

    verified = []

    # Retrieve full descriptions and verify requirements.
    for job_id, card in list(found.items())[:40]:
        try:
            job = process_job(card, session, protocol)

            if job:
                verified.append(job)
                print("Suitable:", job["title"])

            if len(verified) >= 10:
                break

        except Exception as error:
            print("Skipping advertisement:", error)

    output = {
        "generatedAt": now().isoformat(),
        "source": "ViewJobs",
        "searchLocations": LOCATIONS,
        "searchesCompleted": search_count,
        "jobs": verified
    }

    OUTPUT.write_text(
        json.dumps(output, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )

    print("Saved", len(verified), "verified vacancies")
    print("Update completed:", output["generatedAt"])


if __name__ == "__main__":
    main()

