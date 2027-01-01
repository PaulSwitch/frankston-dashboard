
import json
import re
import urllib.request
import urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path

# Frankston Dashboard - ViewJobs vacancy updater
# Geographic searches, 15 km radius.
# Designed for twice-daily GitHub Actions runs.

API_URL = "https://www.viewjobs.com.au/api/mcp"
TIMEZONE = ZoneInfo("Australia/Melbourne")
OUTPUT = Path("jobs.json")

LOCATIONS = [
    "Carrum Downs",
    "Frankston",
    "Seaford",
    "Cranbourne",
    "Dandenong South"
]

SEARCH_RADIUS_KM = 15
PAGE_SIZE = 20
MAX_JOBS = 25
MAX_DETAILS_TO_CHECK = 110

SEARCH_QUERY = "jobs"


def log(message):
    timestamp = datetime.now(TIMEZONE).strftime("%H:%M:%S")
    print(f"[{timestamp}] {message}", flush=True)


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
        content_type = response.headers.get("Content-Type", "")

    if not body.strip():
        return {}, sid

    if "text/event-stream" in content_type:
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
    log("Connecting to ViewJobs")

    initialize = {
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

    result, session = rpc_request(initialize)

    if result.get("error"):
        raise RuntimeError(str(result["error"]))

    protocol = result.get("result", {}).get(
        "protocolVersion",
        "2025-03-26"
    )

    rpc_request(
        {
            "jsonrpc": "2.0",
            "method": "notifications/initialized"
        },
        session,
        protocol
    )

    log("Connected successfully")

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


def get_text(value):
    if isinstance(value, str):
        return value

    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)

    return ""


def get_details(job_id, session, protocol):
    result = call_tool(
        "get_job",
        {"id": job_id},
        session,
        protocol
    )

    data = unpack(result)

    if not isinstance(data, dict):
        return {}

    # Accommodate nested API response formats.
    for key in ("job", "ad", "data"):
        if isinstance(data.get(key), dict):
            data = data[key]
            break

    return data




def has_suitable_experience(title, description):
    title_text = str(title).lower().strip()
    text = f"{title_text} {description}".lower()

    # Exclude nursing-specific positions.
    nursing_patterns = [
        r"\bnurse\b",
        r"\bnursing\b",
        r"\bregistered nurse\b",
        r"\benrolled nurse\b",
        r"\bnurse practitioner\b",
        r"\bclinical nurse\b",
        r"\bnurse unit manager\b",
    ]
    # Exclude healthCare-specific positions.
    healthcare_exclusions = [
       r"\bmedical receptionist\b",
       r"\ballied health assistant\b",
       r"\bpathology collector\b",
       r"\bhospital administration\b",
       r"\bhospital administrator\b",
  ]
    # Exclude management and senior leadership positions.
    management_patterns = [
        r"\bmanager\b",
        r"\bmanagement\b",
        r"\bgeneral manager\b",
        r"\boperations manager\b",
        r"\bteam leader\b",
        r"\bsupervisor\b",
        r"\bdirector\b",
        r"\bhead of\b",
        r"\bchief\b",
        r"\bexecutive\b",
        r"\bsenior manager\b",
        r"\bdepartment manager\b",
    ]


    # Exclude senior and advanced-level positions.
    senior_patterns = [
        r"\bsenior\b",
        r"\bprincipal\b",
        r"\blead developer\b",
        r"\bassociate director\b",
    ]

    for pattern in nursing_patterns + management_patterns + senior_patterns + healthcare_exclusions:
        if re.search(pattern, title_text):
            return False

    # Reject positions explicitly requiring 3 or more years.
    negative_patterns = [
        r"\bminimum\s+(?:of\s+)?(?:[3-9]|\d{2,})\+?\s+years?",
        r"\bat least\s+(?:[3-9]|\d{2,})\+?\s+years?",
        r"\b(?:3|4|5|6|7|8|9)\+?\s+years?\s+(?:of\s+)?experience\s+(?:is\s+)?(?:required|essential)",
        r"\bextensive experience required\b",
        r"\bsignificant experience required\b",
        r"\bseveral years of experience\b",
    ]

    for pattern in negative_patterns:
        if re.search(pattern, text):
            return False

    # Allow entry-level, graduate and jobs requiring
    # up to 2 years of experience.
    return True




def is_local_location(location):
    """
    The ViewJobs API applies the 15 km geographic radius.
    This function additionally rejects interstate and remote results.
    """

    text = str(location).strip().lower()

    if not text:
        return False

    if any(term in text for term in [
        "remote",
        "work from anywhere",
        "australia wide",
        "national"
    ]):
        return False

    interstate = [
        "new south wales",
        "queensland",
        "south australia",
        "western australia",
        "tasmania",
        "northern territory",
        "nsw",
        "qld",
        "sa",
        "wa",
        "tas",
        "nt",
        "act"
    ]

    for state in interstate:
        if re.search(r"\b" + re.escape(state) + r"\b", text):
            log(f"REJECTED INTERSTATE LOCATION: {location}")
            return False

    # Explicit Victorian results are accepted.
    if "victoria" in text or re.search(r"\bvic\b", text):
        return True

    # Some local listings omit their state.
    # The server-side radius filter remains the geographic control.
    return True


def valid_viewjobs_url(url):
    try:
        parsed = urllib.parse.urlparse(url)

        return (
            parsed.scheme == "https"
            and parsed.hostname is not None
            and (
                parsed.hostname == "viewjobs.com.au"
                or parsed.hostname.endswith(".viewjobs.com.au")
            )
        )
    except Exception:
        return False


def process_job(card, session, protocol):
    job_id = card.get("id")

    if not job_id:
        return None

    details = get_details(job_id, session, protocol)

    if not details:
        return None

    metadata = details.get("metadata", {})

    if not isinstance(metadata, dict):
        metadata = {}

    title = (
        card.get("title")
        or details.get("title")
        or ""
    )

    employer = (
        card.get("employer")
        or card.get("company")
        or details.get("employer")
        or details.get("company")
        or metadata.get("company")
        or metadata.get("employer")
        or ""
    )

    location = (
        card.get("location")
        or card.get("town")
        or details.get("location")
        or metadata.get("location")
        or metadata.get("town")
        or ""
    )

    url = (
        card.get("url")
        or details.get("url")
        or ""
    )

    description = (
        details.get("text")
        or details.get("description")
        or metadata.get("description")
        or ""
    )

    description = get_text(description)

    status = str(
        details.get("status")
        or metadata.get("status")
        or ""
    ).lower()

    if any(word in status for word in [
        "expired",
        "closed",
        "withdrawn"
    ]):
        log(f"REJECTED CLOSED VACANCY: {title}")
        return None

    if not title or not employer or not location:
        log("REJECTED: Missing title, employer or location")
        return None

    if not is_local_location(location):
        return None

    if not valid_viewjobs_url(url):
        log(f"REJECTED INVALID URL: {title}")
        return None

    if not has_suitable_experience(title, description):
        log(f"REJECTED EXPERIENCE REQUIREMENTS: {title}")
        return None

    description = re.sub(
        r"\s+",
        " ",
        description
    ).strip()

    if len(description) > 450:
        description = description[:447] + "..."

    training_phrases = [
        "training provided",
        "on-the-job training",
        "on the job training",
        "full training",
        "willing to train",
        "comprehensive training"
    ]

    training = any(
        phrase in description.lower()
        for phrase in training_phrases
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
        "lastChecked": now().strftime(
            "%d %B %Y, %I:%M %p"
        )
    }


def main():
    log("Starting Frankston vacancy update")

    session, protocol = connect()

    
    found = {}
    successful_searches = 0
    failed_searches = 0

    for location in LOCATIONS:
        log(f"Searching: {location}")

        try:
            result = call_tool(
                "search_jobs",
                {
                    "query": SEARCH_QUERY,
                    "place": location,
                    "radius_km": SEARCH_RADIUS_KM,
                    "sort": "newest",
                    "page": 1,
                    "page_size": PAGE_SIZE
                },
                session,
                protocol
            )

            data = unpack(result)

            log("DEBUG: Response type: " + str(type(data).__name__))

            if isinstance(data, dict):
                log("DEBUG: Response keys: " + str(list(data.keys())))

            log(
                "DEBUG: RAW VIEWJOBS RESPONSE: "
                + json.dumps(data, ensure_ascii=False)[:12000]
            )

            cards = find_job_list(data)

            log(f"Found {len(cards)} advertisements")

            for card in cards:
                job_id = card.get("id")

                if job_id:
                    found[job_id] = card

            successful_searches += 1

        except Exception as error:
            failed_searches += 1
            log(f"SEARCH FAILED for {location}: {error}")

    log(f"Unique advertisements: {len(found)}")
    log(f"Successful searches: {successful_searches}")
    log(f"Failed searches: {failed_searches}")


    # Do not overwrite existing data if every search failed.
    if successful_searches == 0:
        raise RuntimeError(
            "All ViewJobs searches failed. "
            "Existing jobs.json preserved."
        )

    verified = []

    for job_id, card in list(found.items())[
        :MAX_DETAILS_TO_CHECK
    ]:
        try:
            job = process_job(card, session, protocol)

            if job:
                verified.append(job)
                log(f"QUALIFYING: {job['title']}")

            if len(verified) >= MAX_JOBS:
                break

        except Exception as error:
            log(f"SKIPPING ADVERTISEMENT: {error}")

    # Preserve existing data if every full-detail lookup failed.
    # An empty result is only saved when detail lookups completed.
    if found and not verified:
        log("No qualifying vacancies found.")

    output = {
        "generatedAt": now().isoformat(),
        "source": "ViewJobs",
        "searchLocations": LOCATIONS,
        "searchRadiusKm": SEARCH_RADIUS_KM,
        "searchesCompleted": successful_searches,
        "searchesFailed": failed_searches,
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
    log(f"Update completed: {output['generatedAt']}")


if __name__ == "__main__":
    main()

