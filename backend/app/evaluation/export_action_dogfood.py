"""Export a persisted Conversation as an unlabeled local H4 dogfood case."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from evaluation.action_dogfood.loader import case_to_record
from evaluation.action_dogfood.models import AnnotationStatus, DogfoodCase
from evaluation.action_dogfood.storage import DogfoodSQLiteReader


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--conversation-id", required=True)
    parser.add_argument("--case-id", required=True)
    parser.add_argument("--output-dir")
    parser.add_argument("--include-existing-actions", action="store_true")
    parser.add_argument("--force", action="store_true")
    return parser


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    if Path(args.case_id).name != args.case_id or args.case_id in {"", ".", ".."}:
        raise SystemExit("case-id must be a simple local filename component.")
    default_dir = Path(__file__).resolve().parents[2] / "data" / "action_dogfood"
    output_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else default_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f"{args.case_id}.json"
    if output.exists() and not args.force:
        raise SystemExit(f"Refusing to overwrite existing case: {output}. Use --force explicitly.")
    if output.exists() and args.force:
        print(f"WARNING: overwriting local dogfood case and any annotations: {output}")
    with DogfoodSQLiteReader(args.database) as reader:
        messages = reader.conversation_messages(args.conversation_id)
        if not messages:
            raise SystemExit(f"Conversation not found or has no evidence: {args.conversation_id}")
        hydration_record = reader.hydration(args.conversation_id)
        case = DogfoodCase(
            case_id=args.case_id,
            description="Exported Conversation snapshot; annotate before H4-D2.",
            conversation_id=args.conversation_id,
            messages=messages,
            initial_actions=reader.actions(args.conversation_id) if args.include_existing_actions else (),
            expected_actions=(),
            safety_critical=False,
            notes="UNLABELED snapshot. Existing Actions, if included, are operational state, not human ground truth.",
            annotation_status=AnnotationStatus.UNLABELED,
            classification_context=reader.classification_context(args.conversation_id) or None,
            hydration=hydration_record[1] if hydration_record else None,
        )
        record = case_to_record(case)
    output.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Exported: {output}\nAnnotation status: UNLABELED\nNext: edit ground truth before any H4-D2 model run.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
