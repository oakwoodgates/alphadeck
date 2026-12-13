import type { SlackWebhookOut } from "../../api/hooks";

// The last Slack delivery to my own webhook, in words (docs/AUTH.md §Settings page). The API hands a machine-safe
// class only (`last_detail`: http_<status>, timeout, connection_failed, error); every sentence a person reads is
// built here, so the wording lives in one place.

const KIND_WORDS: Record<string, string> = {
  armed_call: "an armed call",
  digest: "the nightly digest",
  test: "a test message",
};

/** Slack answered with a status that means this webhook is gone or refused for good. */
const GONE = new Set([403, 404, 410]);

const day = (iso: string) => new Date(iso).toLocaleDateString();

function statusOf(detail: string | null | undefined): number | null {
  const m = /^http_(\d{3})$/.exec(detail ?? "");
  return m ? Number(m[1]) : null;
}

/** What Slack answered, plainly: "Slack answered 404", "Slack could not be reached". */
export function slackAnswer(detail: string | null | undefined): string {
  const status = statusOf(detail);
  if (status != null) return `Slack answered ${status}`;
  if (detail === "timeout") return "Slack did not answer in time";
  if (detail === "connection_failed") return "Slack could not be reached";
  return "the message could not be sent";
}

export type DeliveryLine = {
  /** "worked" (normal text), "failed" (the page's error text), "none" (muted). */
  tone: "worked" | "failed" | "none";
  text: string;
  /** Only on a failed delivery: what to do about it (muted). */
  advice?: string;
};

/** The one status line under "Slack webhook set on <date>." — null when no webhook is set (no line at all). */
export function deliveryLine(s: SlackWebhookOut | undefined): DeliveryLine | null {
  if (!s?.set) return null;
  if (!s.last_attempt_at || s.last_delivered == null) {
    return { tone: "none", text: "No message has been sent to this webhook yet." };
  }
  const kind = KIND_WORDS[s.last_kind ?? ""] ?? "a message";
  const when = day(s.last_attempt_at);
  if (s.last_delivered) {
    return { tone: "worked", text: `Last message delivered on ${when} (${kind}).` };
  }
  const arrived = s.last_success_at ? ` The last message that did arrive was on ${day(s.last_success_at)}.` : "";
  const status = statusOf(s.last_detail);
  let advice: string;
  if (status != null && GONE.has(status)) {
    advice = "Slack no longer accepts this webhook. Replace it, then send a test message.";
  } else if (status != null && status >= 400 && status < 500 && status !== 429) {
    advice = `Slack refused this message (answered ${status}). If it happens again, replace the webhook and send a test message.`;
  } else if (status != null) {
    // 429 (too many messages) and 5xx: a passing fault, never a reason to replace the webhook
    advice = `Slack answered ${status}. The next message will try again.`;
  } else if (s.last_detail === "timeout" || s.last_detail === "connection_failed") {
    advice = "Slack could not be reached. The next message will try again.";
  } else {
    advice = "The message could not be sent. The next message will try again.";
  }
  return {
    tone: "failed",
    text: `Last message not delivered on ${when}: ${slackAnswer(s.last_detail)} (${kind}).`,
    advice: advice + arrived,
  };
}

/** The Notifications tab's error mark: only when a webhook is set and its last delivery failed (WB#3). */
export function lastDeliveryFailed(s: SlackWebhookOut | undefined): boolean {
  return s?.set === true && s.last_delivered === false;
}

export const FAILED_MARK_LABEL = "last Slack message was not delivered";
