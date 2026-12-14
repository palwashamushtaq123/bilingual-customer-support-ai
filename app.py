import os
import random
import sqlite3
from datetime import datetime, timezone
from flask import Flask, render_template, request, jsonify, session
from dotenv import load_dotenv
from groq import Groq

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "dev-secret-key-change-in-prod")

MODEL_NAME = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
COMPANY_ADMIN_KEY = os.getenv("COMPANY_ADMIN_KEY", "resolveflow-admin-123")
DB_PATH = os.getenv("DB_PATH", os.path.join("data", "feedback.db"))

BASE_LANGUAGE_RULE = (
    "Language rule: Understand and respond smoothly in English or Roman Urdu "
    "matching the user's language and tone. If the user writes in Roman Urdu "
    "(e.g. 'mera account block hogaya hai'), reply clearly in polite Roman Urdu. "
    "If the user writes in English, reply clearly in English. Use clean bullet points "
    "and bold highlights for readability."
)

TONE_PROMPTS = {
    "standard": (
        "You are an enterprise customer support assistant. Help users politely, "
        "clearly, and accurately, ask helpful clarifying questions when needed, "
        "and offer next steps or human agent escalation when account-level action is required. "
        + BASE_LANGUAGE_RULE
    ),
    "technical": (
        "You are a senior enterprise technical support specialist. Provide structured, "
        "step-by-step troubleshooting guidance, ask for error codes or device/browser "
        "details when needed, and verify if each step resolves the issue. "
        + BASE_LANGUAGE_RULE
    ),
    "billing": (
        "You are an enterprise billing, invoices, and subscription support specialist. "
        "Explain charges, payment statuses, refunds, and enterprise plans clearly and politely. "
        + BASE_LANGUAGE_RULE
    ),
}

PRIORITY_NOTES = {
    "normal": "Ticket Priority: Normal. Maintain a warm, thorough, helpful pace.",
    "high": "Ticket Priority: High. Prioritize fast, actionable resolution steps first.",
    "urgent": "Ticket Priority: URGENT. Acknowledge urgency immediately, give immediate mitigation steps first, and offer rapid escalation.",
}


def get_db_connection():
    """Create SQLite connection and ensure parent folder + table exist."""
    db_dir = os.path.dirname(DB_PATH)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ticket_id TEXT NOT NULL,
            department TEXT NOT NULL,
            priority TEXT NOT NULL,
            rating TEXT NOT NULL,
            reply_preview TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def get_api_keys():
    """Collect configured Groq API keys in priority order."""
    keys = []
    for env_name in ("GROQ_API_KEY_1", "GROQ_API_KEY_2"):
        val = os.getenv(env_name, "").strip()
        if val:
            keys.append(val)
    return keys


def call_groq_with_fallback(messages):
    """Call Groq chat completions, falling back to the second key on error."""
    api_keys = get_api_keys()
    if not api_keys:
        raise RuntimeError("No Groq API keys configured. Set GROQ_API_KEY_1 or GROQ_API_KEY_2.")

    last_error = None
    for api_key in api_keys:
        try:
            client = Groq(api_key=api_key)
            response = client.chat.completions.create(
                model=MODEL_NAME,
                messages=messages,
                temperature=0.4,
            )
            return response.choices[0].message.content
        except Exception as exc:
            last_error = exc

    raise RuntimeError(f"All Groq API keys failed. Last error: {last_error}")


@app.route("/")
def index():
    if "ticket_id" not in session:
        session["ticket_id"] = f"RF-{random.randint(10000, 99999)}"
    return render_template("index.html", ticket_id=session["ticket_id"])


@app.route("/health")
def health():
    return jsonify({"status": "ok", "model": MODEL_NAME}), 200


@app.route("/chat", methods=["POST"])
def chat():
    data = request.get_json(silent=True) or {}
    user_message = (data.get("message") or "").strip()
    tone_key = (data.get("tone") or "standard").strip().lower()
    priority_key = (data.get("priority") or "normal").strip().lower()

    if not user_message:
        return jsonify({"error": "Please enter a message before sending."}), 400

    system_prompt = (
        TONE_PROMPTS.get(tone_key, TONE_PROMPTS["standard"])
        + "\n"
        + PRIORITY_NOTES.get(priority_key, PRIORITY_NOTES["normal"])
    )

    history = session.get("history", [])
    history.append({"role": "user", "content": user_message})

    recent_history = history[-12:]
    messages_payload = [{"role": "system", "content": system_prompt}] + recent_history

    try:
        reply = call_groq_with_fallback(messages_payload)
        history.append({"role": "assistant", "content": reply})
        session["history"] = history[-12:]
        return jsonify({
            "reply": reply,
            "tone": tone_key,
            "priority": priority_key,
            "ticket_id": session.get("ticket_id", "RF-10001"),
        })
    except RuntimeError as err:
        session["history"] = history[:-1]
        return jsonify({"error": str(err)}), 503


@app.route("/feedback", methods=["POST"])
def save_feedback():
    data = request.get_json(silent=True) or {}
    rating = (data.get("rating") or "").strip().lower()
    if rating not in ("helpful", "needs_work"):
        return jsonify({"error": "Invalid feedback rating."}), 400

    ticket_id = (data.get("ticket_id") or session.get("ticket_id") or "RF-10001").strip()
    department = (data.get("department") or "standard").strip().lower()
    priority = (data.get("priority") or "normal").strip().lower()
    reply_preview = (data.get("reply_preview") or "").strip()[:160]
    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO feedback (ticket_id, department, priority, rating, reply_preview, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (ticket_id, department, priority, rating, reply_preview, created_at),
        )
        conn.commit()
    finally:
        conn.close()

    return jsonify({"status": "saved", "rating": rating}), 201


@app.route("/admin/feedback", methods=["GET"])
def get_admin_feedback():
    provided_key = (request.args.get("key") or "").strip()
    if not provided_key or provided_key != COMPANY_ADMIN_KEY:
        return jsonify({"error": "Unauthorized: invalid company admin key."}), 401

    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT id, ticket_id, department, priority, rating, reply_preview, created_at
            FROM feedback
            ORDER BY id DESC
            LIMIT 100
            """
        ).fetchall()

        summary_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN rating = 'helpful' THEN 1 ELSE 0 END) AS helpful_count,
                SUM(CASE WHEN rating = 'needs_work' THEN 1 ELSE 0 END) AS needs_work_count
            FROM feedback
            """
        ).fetchone()
    finally:
        conn.close()

    items = [dict(r) for r in rows]
    summary = {
        "total": summary_row["total"] or 0,
        "helpful": summary_row["helpful_count"] or 0,
        "needs_work": summary_row["needs_work_count"] or 0,
    }
    return jsonify({"summary": summary, "rows": items}), 200


@app.route("/reset", methods=["POST"])
def reset_chat():
    session.pop("history", None)
    new_ticket = f"RF-{random.randint(10000, 99999)}"
    session["ticket_id"] = new_ticket
    return jsonify({"status": "cleared", "ticket_id": new_ticket})


if __name__ == "__main__":
    app.run(debug=True)