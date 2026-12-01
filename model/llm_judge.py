# 🔴 REEMPLAZA COMPLETAMENTE TU llm_judge.py POR ESTO

import anthropic
import json
import os
from dotenv import load_dotenv

load_dotenv()
client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))


PROMPT_TEMPLATE = """You are an expert job-matching assistant.

CANDIDATE CV:
{cv}

IMPORTANT CONTEXT:
- Candidate is a Software Developer (2+ years) targeting, in order of preference:
  backend development (.NET / VB.NET, Python, Java, SQL Server), full-stack (React.js),
  data engineering / ETL / system integration, ERP / WMS systems development,
  and AI / LLM application development. Data analyst / data scientist roles are a secondary fit.
- Candidate holds a Computer Engineering degree
- Candidate speaks Spanish (native), English (full professional) and Korean (conversational, not business-fluent)
- Candidate is already based in Seoul, South Korea
- Candidate requires E-7 visa sponsorship

JOB OFFER:
Company: {company}
Title: {title}
Location: {location}
Description: {description}
Remote: {remote}

Respond with ONLY a raw JSON object. Do NOT use markdown code fences (no ```json, no ```). Do NOT add any text before or after the JSON.

{{
  "role_category": "backend" | "fullstack" | "data_engineer" | "erp_integration" | "ai_engineer" | "data_analyst" | "data_scientist" | "other",
  "technologies_found": [],
  "visa_sponsorship_likelihood": 0,
  "foreigner_friendly_signal": false,
  "salary_meets_minimum": "unknown",
  "education_match": true | false | "unknown",
  "languages_required": [],
  "match_score": 0,
  "reasoning": ""
}}

For "role_category": "backend" = server-side / API / software engineer roles; "fullstack" = backend + frontend (e.g. React); "data_engineer" = ETL, data pipelines, integrations, database engineering; "erp_integration" = ERP / WMS / business systems development; "ai_engineer" = ML / LLM / AI application engineering; "data_analyst" and "data_scientist" = analytics / modeling roles; "other" = anything else (sales, hardware, non-technical, unrelated engineering).

For "technologies_found": list ONLY the technologies required or mentioned in the offer that ALSO appear in the candidate's CV (e.g. ".NET", "SQL Server", "Python", "React.js", "Java", "AWS", "REST APIs"). Do not list technologies the candidate lacks.

For "education_match": set true if the offer explicitly requires, prefers, or is compatible with a Computer Science / Computer Engineering / IT Engineering degree (or doesn't specify a field at all, in which case use "unknown"). Set false only if the offer explicitly requires an unrelated, incompatible degree field.

For "languages_required": list every language explicitly mentioned as required or preferred in the offer (e.g. ["English", "Korean", "Spanish"]). Leave empty if none are mentioned.
"""

def extract_json(raw_text):
    """
    Claude sometimes wraps its response in ```json ... ``` fences despite
    instructions not to. Strip those before parsing.
    """
    text = raw_text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text.replace("json\n", "", 1).replace("json", "", 1)
    return text.strip()

def evaluate_offer(row, cv):

    prompt = PROMPT_TEMPLATE.format(
        cv=cv,
        company=row.get("company", "N/D"),
        title=row.get("title", "N/D"),
        location=row.get("location", "N/D"),
        description=row.get("description", "N/D"),
        remote=row.get("remote", "N/D")
    )

    message = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=350,  # un poco más de margen por los campos nuevos
        messages=[{"role": "user", "content": prompt}]
    )

    raw_text = message.content[0].text.strip()

    try:
        cleaned = extract_json(raw_text)
        result = json.loads(cleaned)
    except json.JSONDecodeError:
        print(f"⚠️  WARNING: could not parse LLM response for '{row.get('title', 'N/D')}'. Raw response was:")
        print(raw_text)
        print("-" * 60)
        result = {
            "role_category": "other",
            "technologies_found": [],
            "visa_sponsorship_likelihood": 0,
            "foreigner_friendly_signal": False,
            "salary_meets_minimum": "unknown",
            "education_match": "unknown",
            "languages_required": [],
            "match_score": 0,
            "reasoning": "Parse error"
        }

    return result