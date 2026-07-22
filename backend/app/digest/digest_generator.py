"""Build typed digests and render them as deterministic console text."""

from datetime import datetime, timezone

from models.classification import ClassificationBuckets, ClassifiedEmail
from models.digest import Digest, DigestItem, DigestSection


SECTION_BUCKETS = (
    ("High Priority", "high"),
    ("Medium Priority", "medium"),
    ("Low Priority", "low"),
)


def _to_digest_item(classified_email: ClassifiedEmail):
    email = classified_email.email
    classification = classified_email.classification
    return DigestItem(
        email_id=email.id,
        thread_id=email.thread_id,
        sender_name=email.from_name,
        sender_email=email.from_email,
        subject=email.subject,
        received_at=email.received_at,
        priority=classification.priority,
        requires_action=classification.requires_action,
        reason=classification.reason,
        matched_rule=classification.matched_rule,
        suggested_action=classification.suggested_action,
        has_attachments=email.has_attachments,
    )


def build_digest(buckets: ClassificationBuckets, generated_at: datetime | None = None) -> Digest:
    """Build the authoritative channel-independent digest from typed buckets."""
    if not isinstance(buckets, ClassificationBuckets):
        raise TypeError("build_digest requires ClassificationBuckets.")
    if generated_at is None:
        generated_at = datetime.now(timezone.utc)

    sections = []
    all_items = []
    for section_name, bucket_name in SECTION_BUCKETS:
        items = tuple(_to_digest_item(item) for item in getattr(buckets, bucket_name))
        sections.append(DigestSection(name=section_name, items=items))
        all_items.extend(items)

    return Digest(
        generated_at=generated_at,
        total_count=len(all_items),
        action_required_count=sum(item.requires_action for item in all_items),
        sections=tuple(sections),
    )


def _render_item(index: int, item: DigestItem):
    lines = [f"{index}. {item.subject}", f" From: {item.sender_email}"]
    if item.sender_name:
        lines.append(f" Sender: {item.sender_name}")
    lines.append(f" Reason: {item.reason}")
    lines.append(f" Action required: {'Yes' if item.requires_action else 'No'}")
    if item.suggested_action:
        lines.append(f" Suggested action: {item.suggested_action}")
    return "\n".join(lines) + "\n"


def render_digest_text(digest: Digest) -> str:
    """Render the typed digest without exposing raw email bodies."""
    if not isinstance(digest, Digest):
        raise TypeError("render_digest_text requires a Digest.")

    sections_by_name = {section.name: section for section in digest.sections}
    lines = [
        "========== Email Digest ==========",
        f"Total emails scanned: {digest.total_count}",
        f"Action required: {digest.action_required_count}",
    ]
    for section_name, _bucket_name in SECTION_BUCKETS:
        section = sections_by_name.get(section_name, DigestSection(section_name, ()))
        lines.append(f"{section_name}: {len(section.items)}")

    for section_name, _bucket_name in SECTION_BUCKETS:
        section = sections_by_name.get(section_name, DigestSection(section_name, ()))
        lines.append(f"{section_name}: ")
        if section_name == "Low Priority":
            lines.append(f"{len(section.items)} low-priority email(s) summarized.")
            continue
        for index, item in enumerate(section.items, start=1):
            lines.append(_render_item(index, item))

    return "\n".join(lines)
