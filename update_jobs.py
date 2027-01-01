
import json
import re
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path

# ==========================================
# FRANKSTON DASHBOARD - VIEWJOBS UPDATER
# Personal use only
# ==========================================

API_URL = "https://www.viewjobs.com.au/api/mcp"
TIMEZONE = ZoneInfo("Australia/Melbourne")
OUTPUT = Path("jobs.json")

LOCATIONS = [
    "Carrum Downs",
    "Frankston",
    "Seaford",
    "Cranbourne",
    "Melbourne",
    "Dandenong South"
]

SEARCH_QUERY = (
    "entry level no experience required "
    "training provided trainee junior"
)

MAX_JOBS = 35
MAX_SEARCH_RESULTS = 15


def now():
    return datetime.now(TIMEZONE)


def log(message):
    print(f"[{now():%H:%M:%S}] {message}", flush=True)


# ==========================================
# VIEWJOBS CONNECTION
# ==========================================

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
        session = response.headers.get("Mcp-Session-Id")
        content_type = response.headers.get("Content-Type", "")

    if not body.strip():
        return {}, session

    if "text/event-stream" in content_type:
        messages = []

        for line in body.splitlines():
            if line.startswith("data:"):
                try:
                    messages.append(
                        json.loads(line[5:].strip())
                    )
                except json.JSONDecodeError:
                    continue

        if not messages:
            raise RuntimeError("Empty ViewJobs response")

        return messages[-1], session

    return json.loads(body), session


def connect():

    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {
                "name": "frankston-dashboard",
                "version": "2.0"
            }
        }
    }

    result, session = rpc_request(payload)

    if result.get("error"):
        raise RuntimeError(str(result["error"]))

    protocol = result.get(
        "result", {}
    ).get("protocolVersion", "2025-03-26")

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
        raise RuntimeError(str(result.get("content", result)))

    return result


# ==========================================
# RESPONSE PROCESSING
# ==========================================

def unpack(result):

    structured = result.get("structuredContent")

    if structured is not None:
        return structured

    for item in result.get("content", []):

        if item.get("type") == "text":

            content = item.get("text", "")

            try:
                return json.loads(content)
            except json.JSONDecodeError:
                return {"text": content}

    return result


def find_job_list(data):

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


def get_job_details(job_id, session, protocol):

    result = call_tool(
        "get_job",
        {"id": job_id},
        session,
        protocol
    )

    return unpack(result)


# ==========================================
# LOCATION VERIFICATION
# ==========================================

def normalise_location(value):

    value = str(value or "").lower()

    value = re.sub(
        r"\b(victoria|vic)\b",
        " ",
        value
    )

    value = re.sub(r"\b\d{4}\b", " ", value)

    value = re.sub(r"[^a-z ]", " ", value)

    return " ".join(value.split())


def approved_location(value):

    location = normalise_location(value)

    for approved in LOCATIONS:

        pattern = (
            r"(?<![a-z])"
            + re.escape(approved.lower())
            + r"(?![a-z])"
        )

        if re.search(pattern, location):
            return approved

    return None


# ==========================================
# EXPERIENCE VERIFICATION
# ==========================================

POSITIVE_TERMS = [
    "no experience required",
    "no previous experience",
    "no prior experience",
    "experience not required",
    "experience is not required",
    "no experience necessary",
    "training provided",
    "full training",
    "on the job training",
    "on-the-job training",
    "comprehensive training",
    "willing to train",
    "entry level",
    "entry-level",
    "trainee",
    "junior position",
    "junior role"
]

NEGATIVE_TERMS = [
    "minimum 2 years experience",
    "minimum 3 years experience",
    "at least 2 years experience",
    "at least 3 years experience",
    "previous experience essential",
    "experience is essential",
    "must have experience",
    "demonstrated experience required"
]


def suitable_experience(description):

    text = re.sub(
        r"[-–—]",
        " ",
        str(description or "").lower()
    )

    text = " ".join(text.split())

    if any(term in text for term in NEGATIVE_TERMS):
        return False

    return any(
        term in text for term in POSITIVE_TERMS
    )


def training_provided(description):

    text = str(description or "").lower()

    terms = [
        "training provided",
        "full training",
        "on-the-job training",
        "on the job training",
        "comprehensive training",
        "willing to train"
    ]

    return any(term in text for term in terms)


# ==========================================
# BUILD VACANCY RECORD
# ==========================================

def process_job(card, session, protocol):

    job_id = card.get("id")

    if not job_id:
        return None

    details = get_job_details(
        job_id,
        session,
        protocol
    )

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
        description = json.dumps(description)

    description = str(description)

    title = (
        card.get("title")
        or details.get("title")
        or ""
    )

    employer = (
        card.get("employer")
        or card.get("company")
        or metadata.get("company")
        or metadata.get("employer")
        or details.get("employer")
        or ""
    )

    location = (
        card.get("location")
        or card.get("town")
        or metadata.get("location")
        or metadata.get("town")
        or details.get("location")
        or ""
    )

    # Reject any vacancy outside our five locations.
    approved = approved_location(location)

    if not approved:
        log(f"Rejected location: {location}")
        return None

    if not title or not employer:
        log("Rejected: missing title or employer")
        return None

    if not suitable_experience(description):
        log(f"Rejected experience requirements: {title}")
        return None

    status = str(
        details.get("status", metadata.get("status", ""))
    ).lower()

    if "expired" in status or "closed" in status:
        return None

    url = (
        card.get("url")
        or details.get("url")
        or ""
    )

    if not isinstance(url, str):
        return None

    if not url.startswith("https://"):
        return None

    # Preserve the genuine advertised application URL.

    pay = (
        card.get("pay")
        or metadata.get("salary")
        or metadata.get("pay")
        or ""
    )

    if not pay:
        low = metadata.get("pay_range_low")
        high = metadata.get("pay_range_high")

        if low and high:
            pay = f"${low}–${high}"
        elif low:
            pay = f"From ${low}"

    description = re.sub(
        r"\s+",
        " ",
        description
    ).strip()

    if len(description) > 450:
        description = description[:447] + "..."

    training = training_provided(description)

    return {
        "statusLabel": (
            "Advertised · Training provided"
            if training
            else "Advertised · No experience required"
        ),
        "title": title,
        "employer": employer,
        "location": approved,
        "pay": pay,
        "description": description,
        "source": "ViewJobs",
        "url": url,
        "lastChecked": now().strftime(
            "%d %B %Y, %I:%M %p"
        )
    }


# ==========================================
# MAIN SEARCH
# ==========================================

def main():

    log("Starting Frankston vacancy update")

    session, protocol = connect()

    found = {}
    successful_searches = 0

    for location in LOCATIONS:

        log(f"Searching: {location}")

        try:

            result = call_tool(
                "search_jobs",
                {
                    "query": SEARCH_QUERY,
                    "place": location,
                    "sort": "relevance",
                    "page_size": MAX_SEARCH_RESULTS
                },
                session,
                protocol
            )

            data = unpack(result)
            cards = find_job_list(data)

            successful_searches += 1

            log(f"Found {len(cards)} results for {location}")

            for card in cards:

                if isinstance(card, dict):

                    job_id = card.get("id")

                    if job_id:
                        found[job_id] = card

        except Exception as error:

            log(f"Search failed for {location}: {error}")

    if successful_searches == 0:
        raise RuntimeError(
            "All ViewJobs searches failed. Existing jobs.json preserved."
        )

    log(f"Total unique advertisements: {len(found)}")

    verified = []
    seen = set()

    for job_id, card in found.items():

        if len(verified) >= MAX_JOBS:
            break

        try:

            job = process_job(
                card,
                session,
                protocol
            )

            if not job:
                continue

            identity = (
                job["title"].lower().strip(),
                job["employer"].lower().strip(),
                job["location"].lower().strip()
            )

            if identity in seen:
                continue

            seen.add(identity)
            verified.append(job)

            log(
                "ACCEPTED: "
                + job["title"]
                + " | "
                + job["employer"]
                + " | "
                + job["location"]
            )

        except Exception as error:

            log(f"Skipped job {job_id}: {error}")

    output = {
        "generatedAt": now().isoformat(),
        "source": "ViewJobs",
        "searchLocations": LOCATIONS,
        "searchesCompleted": successful_searches,
        "jobs": verified
    }

    OUTPUT.write_text(
        json.dumps(
            output,
            indent=2,
            ensure_ascii=False
        ),
        encoding="utf-8"
    )

    log(f"Saved {len(verified)} qualifying vacancies")
    log("Vacancy update completed successfully")


if __name__ == "__main__":
    main()
