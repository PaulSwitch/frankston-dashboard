
import json
import re
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.parse import urlparse

# FRANKSTON DASHBOARD - VIEWJOBS UPDATER

API_URL = "https://www.viewjobs.com.au/api/mcp"
TIMEZONE = ZoneInfo("Australia/Melbourne")
OUTPUT = Path("jobs.json")

LOCATIONS = [
    "Carrum Downs, Victoria",
    "Frankston, Victoria",
    "Seaford, Victoria",
    "Cranbourne, Victoria",
    "Dandenong South, Victoria"
]

APPROVED = {
    "carrum downs": "Carrum Downs",
    "frankston": "Frankston",
    "seaford": "Seaford",
    "cranbourne": "Cranbourne",
    "dandenong south": "Dandenong South"
}

SEARCH_QUERY = (
    "entry level jobs no experience required "
    "training provided trainee junior"
)

MAX_JOBS = 10
PAGE_SIZE = 20


def now():
    return datetime.now(TIMEZONE)


def log(message):
    print(f"[{now():%H:%M:%S}] {message}", flush=True)


def clean(value):
    if isinstance(value, str):
        return re.sub(r"\s+", " ", value).strip()

    if isinstance(value, dict):
        for key in ("text", "value", "name", "label"):
            if value.get(key):
                return clean(value[key])

    return ""


# ---------------- MCP CONNECTION ----------------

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
        content_type = response.headers.get("Content-Type", "")
        sid = response.headers.get("Mcp-Session-Id")

    if not body.strip():
        return {}, sid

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

        return messages[-1], sid

    return json.loads(body), sid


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

    result, _ = rpc_request(
        payload, session, protocol
    )

    if result.get("error"):
        raise RuntimeError(str(result["error"]))

    result = result.get("result", {})

    if result.get("isError"):
        raise RuntimeError(str(result))

    return result


# ---------------- RESPONSE EXTRACTION ----------------

def unpack(result):

    structured = result.get("structuredContent")

    if structured is not None:
        return structured

    for item in result.get("content", []):
        if item.get("type") == "text":
            try:
                return json.loads(item.get("text", ""))
            except json.JSONDecodeError:
                return {"text": item.get("text", "")}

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


def get_full_job(job_id, session, protocol):

    result = call_tool(
        "get_job",
        {"id": job_id},
        session,
        protocol
    )

    return unpack(result)


# ---------------- FIELD EXTRACTION ----------------

def get_metadata(details):

    value = details.get("metadata", {})

    return value if isinstance(value, dict) else {}


def extract_description(details):

    metadata = get_metadata(details)

    for source in (details, metadata):

        for key in (
            "description",
            "text",
            "content",
            "job_description"
        ):

            value = source.get(key)

            if isinstance(value, str) and value.strip():
                return value.strip()

            if isinstance(value, dict):
                for field in ("text", "description", "content"):
                    if isinstance(value.get(field), str):
                        return value[field]

    return ""


def extract_field(card, details, keys):

    metadata = get_metadata(details)

    for source in (card, details, metadata):

        for key in keys:

            value = clean(source.get(key))

            if value:
                return value

    return ""


def verify_location(card, details):

    metadata = get_metadata(details)

    location_fields = (
        "location",
        "town",
        "suburb",
        "city",
        "job_location",
        "workplace_location"
    )

    values = []

    for source in (card, details, metadata):

        for field in location_fields:

            value = clean(source.get(field))

            if value and value not in values:
                values.append(value)

    if not values:
        log("REJECTED: Location missing")
        return None

    matches = []

    for value in values:

        normalised = value.lower()

        normalised = re.sub(
            r"\b(victoria|vic)\b",
            " ",
            normalised
        )

        normalised = re.sub(
            r"\b\d{4}\b",
            " ",
            normalised
        )

        normalised = re.sub(
            r"[^a-z ]",
            " ",
            normalised
        )

        normalised = " ".join(normalised.split())

        matched = None

        for suburb, display in APPROVED.items():

            if normalised == suburb:
                matched = display
                break

        if not matched:
            log("REJECTED LOCATION: " + value)
            return None

        matches.append(matched)

    if len(set(matches)) != 1:
        log("REJECTED: Conflicting location fields")
        return None

    return matches[0]


# ---------------- EXPERIENCE FILTER ----------------

POSITIVE_TERMS = [
    "no experience required",
    "no previous experience",
    "no prior experience",
    "experience not required",
    "experience is not required",
    "no experience necessary",
    "no experience needed",
    "training provided",
    "full training provided",
    "comprehensive training",
    "on-the-job training",
    "on the job training",
    "willing to train"
]

NEGATIVE_PATTERNS = [
    r"minimum\s+\d+\s+years?\s+experience",
    r"at least\s+\d+\s+years?\s+experience",
    r"previous experience essential",
    r"experience is essential",
    r"must have experience",
    r"demonstrated experience required",
    r"experience preferred",
    r"previous experience required"
]


def has_suitable_experience(description):

    text = description.lower()

    for pattern in NEGATIVE_PATTERNS:
        if re.search(pattern, text):
            return False

    return any(
        term in text for term in POSITIVE_TERMS
    )


def training_provided(description):

    text = description.lower()

    return any(term in text for term in [
        "training provided",
        "full training",
        "comprehensive training",
        "on-the-job training",
        "on the job training",
        "willing to train"
    ])


# ---------------- URL VALIDATION ----------------

def valid_url(url):

    try:
        parsed = urlparse(url)

        return (
            parsed.scheme == "https"
            and parsed.hostname in (
                "viewjobs.com.au",
                "www.viewjobs.com.au"
            )
            and parsed.path.startswith("/listing/")
        )

    except Exception:
        return False


# ---------------- PROCESS VACANCY ----------------

def process_job(card, session, protocol):

    job_id = card.get("id")

    if not job_id:
        return None

    details = get_full_job(
        job_id, session, protocol
    )

    if not isinstance(details, dict):
        return None

    metadata = get_metadata(details)

    title = extract_field(
        card, details,
        ("title", "job_title", "name")
    )

    employer = extract_field(
        card, details,
        ("employer", "company", "company_name", "employer_name")
    )

    if not title or not employer:
        log("REJECTED: Missing title or employer")
        return None

    # Check actual advertised location first.
    location = verify_location(card, details)

    if not location:
        return None

    description = extract_description(details)

    if not description:
        log("REJECTED: Missing description: " + title)
        return None

    status = str(
        details.get("status")
        or metadata.get("status")
        or ""
    ).lower()

    if any(term in status for term in (
        "expired", "closed", "withdrawn"
    )):
        log("REJECTED: Closed vacancy: " + title)
        return None

    if not has_suitable_experience(description):
        log("REJECTED EXPERIENCE: " + title)
        return None

    url = (
        card.get("url")
        or details.get("url")
        or metadata.get("url")
        or ""
    )

    if not valid_url(url):
        log("REJECTED URL: " + title)
        return None

    description = re.sub(
        r"\s+", " ", description
    ).strip()

    if len(description) > 450:
        description = description[:447] + "..."

    pay = clean(
        card.get("pay")
        or metadata.get("salary")
        or metadata.get("pay")
    )

    if not pay:

        low = metadata.get("pay_range_low")
        high = metadata.get("pay_range_high")

        if low and high:
            pay = f"${low}–${high}"
        elif low:
            pay = f"From ${low}"

    training = training_provided(description)

    return {
        "statusLabel": (
            "Advertised · Training provided"
            if training
            else "Advertised · No experience required"
        ),
        "title": title,
        "employer": employer,
        "location": location,
        "pay": pay,
        "description": description,
        "source": "ViewJobs",
        "url": url,
        "lastChecked": now().strftime(
            "%d %B %Y, %I:%M %p"
        )
    }


# ---------------- MAIN ----------------

def main():

    log("Starting Frankston vacancy update")

    session, protocol = connect()

    found = {}
    completed = 0

    for location in LOCATIONS:

        log("Searching: " + location)

        result = call_tool(
            "search_jobs",
            {
                "query": SEARCH_QUERY,
                "place": location,
                "sort": "newest",
                "page_size": PAGE_SIZE
            },
            session,
            protocol
        )

        cards = find_job_list(unpack(result))

        log(f"Found {len(cards)} advertisements")

        for card in cards:

            if not isinstance(card, dict):
                continue

            job_id = card.get("id")

            if job_id:
                found[job_id] = card

        completed += 1

    if completed != len(LOCATIONS):
        raise RuntimeError("Incomplete location searches")

    log("Unique advertisements: " + str(len(found)))

    verified = []
    seen = set()

    for job_id, card in found.items():

        if len(verified) >= MAX_JOBS:
            break

        try:

            job = process_job(
                card, session, protocol
            )

            if not job:
                continue

            identity = (
                job["title"].lower(),
                job["employer"].lower(),
                job["location"].lower()
            )

            if identity in seen:
                log("REJECTED DUPLICATE: " + job["title"])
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

            log(
                "Skipping "
                + str(job_id)
                + ": "
                + str(error)
            )

    log("Qualifying vacancies: " + str(len(verified)))

    # Protect the existing database.
    if not verified:

        log("No qualifying vacancies found.")
        log("Existing jobs.json preserved.")
        return

    output = {
        "generatedAt": now().isoformat(),
        "source": "ViewJobs",
        "searchLocations": LOCATIONS,
        "searchesCompleted": completed,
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

    log("Saved " + str(len(verified)) + " vacancies")
    log("Update completed: " + output["generatedAt"])


if __name__ == "__main__":
    main()

