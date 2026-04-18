"""
Slack human-in-the-loop approval tool for the self-healing agent.
Sends approval requests and waits for human response.
"""
import logging
import os
import threading
import time
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)

SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN", "")
SLACK_ONCALL_CHANNEL = os.getenv("SLACK_ONCALL_CHANNEL", "#ml-oncall")
APPROVAL_TIMEOUT_SECONDS = int(os.getenv("APPROVAL_TIMEOUT_SECONDS", 600))

# In-memory approval state (in production, use Redis)
_approval_state: dict[str, dict] = {}
_approval_lock = threading.Lock()


def send_slack_approval_request(
    action_description: str,
    action_type: str,
    risk_level: str,
    reasoning: str,
    timeout_seconds: int = APPROVAL_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """
    Send a Slack approval request and wait for human response.

    Args:
        action_description: What the agent wants to do
        action_type: Type of action (rollback, retrain, scale, etc.)
        risk_level: Risk level (low, medium, high)
        reasoning: Agent's reasoning for this action
        timeout_seconds: How long to wait for approval

    Returns:
        Dictionary with approval status ('approved', 'rejected', 'timeout')
    """
    result = {
        "approved": False,
        "status": "pending",
        "action_type": action_type,
        "risk_level": risk_level,
        "responded_by": None,
        "response_time_seconds": None,
        "error": None,
        "timestamp": datetime.utcnow().isoformat(),
    }

    if not SLACK_BOT_TOKEN:
        logger.warning("Slack not configured — auto-approving low/medium risk actions")
        if risk_level in ("low", "medium"):
            result["approved"] = True
            result["status"] = "auto_approved"
            result["responded_by"] = "system (slack not configured)"
        else:
            result["status"] = "rejected"
            result["error"] = "Slack not configured and action is high risk"
        return result

    try:
        from slack_sdk import WebClient

        client = WebClient(token=SLACK_BOT_TOKEN)
        approval_id = f"approval_{int(time.time())}"

        # Risk level emoji
        risk_emoji = {"low": "🟡", "medium": "🟠", "high": "🔴"}.get(risk_level, "⚪")

        # Build Slack Block Kit message
        blocks = [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": f"{risk_emoji} Self-Healing Agent — Approval Required",
                },
            },
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*Action Type:*\n{action_type}"},
                    {"type": "mrkdwn", "text": f"*Risk Level:*\n{risk_level.upper()}"},
                ],
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Proposed Action:*\n{action_description}",
                },
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Agent Reasoning:*\n_{reasoning}_",
                },
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"⏱️ *Auto-timeout in {timeout_seconds // 60} minutes* — will default to safest action",
                },
            },
            {
                "type": "actions",
                "block_id": approval_id,
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "✅ Approve"},
                        "style": "primary",
                        "value": "approved",
                        "action_id": f"{approval_id}_approve",
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "❌ Reject"},
                        "style": "danger",
                        "value": "rejected",
                        "action_id": f"{approval_id}_reject",
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "💬 Ask Agent"},
                        "value": "question",
                        "action_id": f"{approval_id}_question",
                    },
                ],
            },
        ]

        # Send message
        response = client.chat_postMessage(
            channel=SLACK_ONCALL_CHANNEL,
            blocks=blocks,
            text=f"Approval required: {action_description[:100]}",
        )

        message_ts = response["ts"]
        result["slack_message_ts"] = message_ts

        # Register pending approval
        with _approval_lock:
            _approval_state[approval_id] = {
                "status": "pending",
                "message_ts": message_ts,
            }

        logger.info(f"Slack approval request sent: {approval_id}")

        # Poll for response
        start_time = time.time()
        while time.time() - start_time < timeout_seconds:
            time.sleep(5)
            with _approval_lock:
                state = _approval_state.get(approval_id, {})
                if state.get("status") != "pending":
                    result["approved"] = state.get("status") == "approved"
                    result["status"] = state.get("status")
                    result["responded_by"] = state.get("user")
                    result["response_time_seconds"] = round(time.time() - start_time, 1)

                    # Update Slack message to show decision
                    try:
                        client.chat_update(
                            channel=SLACK_ONCALL_CHANNEL,
                            ts=message_ts,
                            text=f"{'✅ Approved' if result['approved'] else '❌ Rejected'} by {result['responded_by']}",
                            blocks=[],
                        )
                    except Exception:
                        pass

                    return result

        # Timeout — default to safest action
        result["status"] = "timeout"
        result["approved"] = False
        result["response_time_seconds"] = timeout_seconds

        logger.warning(
            f"Approval timeout for {action_type} after {timeout_seconds}s — defaulting to safe action"
        )

        # Notify timeout in Slack
        try:
            client.chat_postMessage(
                channel=SLACK_ONCALL_CHANNEL,
                thread_ts=message_ts,
                text=f"⏱️ Approval timed out after {timeout_seconds // 60} minutes. Defaulting to safest available action.",
            )
        except Exception:
            pass

    except ImportError:
        result["error"] = "slack_sdk not installed"
        # Auto-approve low risk when Slack unavailable
        if risk_level == "low":
            result["approved"] = True
            result["status"] = "auto_approved"
    except Exception as e:
        result["error"] = str(e)
        logger.error(f"Slack approval request failed: {e}")

    return result


def handle_slack_action(payload: dict) -> None:
    """
    Handle incoming Slack interactive action (called by webhook handler).
    Updates the approval state.
    """
    try:
        actions = payload.get("actions", [])
        user = payload.get("user", {}).get("name", "unknown")

        for action in actions:
            action_id = action.get("action_id", "")
            value = action.get("value", "")

            # Extract approval_id from action_id
            parts = action_id.rsplit("_", 1)
            if len(parts) == 2:
                approval_id = parts[0]
                with _approval_lock:
                    if approval_id in _approval_state:
                        _approval_state[approval_id]["status"] = value
                        _approval_state[approval_id]["user"] = user
                        logger.info(f"Approval {approval_id}: {value} by {user}")

    except Exception as e:
        logger.error(f"Error handling Slack action: {e}")
