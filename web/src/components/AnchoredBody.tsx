import { useMemo, useRef, type KeyboardEvent } from "react";
import { locateAnchor, type CommentItem } from "../review";

interface Props {
  body: string;
  comments: CommentItem[];
  selectedId: string;
  onSelect: (id: string) => void;
  onSelectText: (range: { start: number; end: number } | null) => void;
}

function selectionOffsets(container: HTMLElement | null) {
  if (!container) return null;
  const selection = window.getSelection();
  if (!selection || selection.rangeCount === 0 || selection.isCollapsed) return null;
  const range = selection.getRangeAt(0);
  if (!container.contains(range.commonAncestorContainer)) return null;
  const pre = document.createRange();
  pre.selectNodeContents(container);
  pre.setEnd(range.startContainer, range.startOffset);
  const start = pre.toString().length;
  const end = start + range.toString().length;
  return end > start ? { start, end } : null;
}

export default function AnchoredBody({
  body,
  comments,
  selectedId,
  onSelect,
  onSelectText,
}: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const segments = useMemo(() => {
    const marks = comments
      .map((comment) => ({ comment, loc: locateAnchor(body, comment.anchor) }))
      .filter((item) => item.loc.start !== null && item.loc.end !== null)
      .sort((a, b) => (a.loc.start ?? 0) - (b.loc.start ?? 0));
    const parts: { text: string; id: string }[] = [];
    let cursor = 0;
    for (const { comment, loc } of marks) {
      const start = loc.start as number;
      const end = loc.end as number;
      if (start < cursor) continue;
      if (start > cursor) parts.push({ text: body.slice(cursor, start), id: "" });
      parts.push({ text: body.slice(start, end), id: comment.id });
      cursor = end;
    }
    if (cursor < body.length) parts.push({ text: body.slice(cursor), id: "" });
    return parts;
  }, [body, comments]);

  const handleKeyDown = (event: KeyboardEvent<HTMLElement>, id: string) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onSelect(id);
    }
  };

  return (
    <div
      ref={ref}
      className="max-h-80 overflow-auto whitespace-pre-wrap rounded border border-line bg-white p-3 text-sm leading-6 text-ink-700"
      onMouseUp={() => onSelectText(selectionOffsets(ref.current))}
    >
      {segments.map((segment, index) =>
        segment.id ? (
          <mark
            key={`${segment.id}-${index}`}
            role="button"
            tabIndex={0}
            onClick={() => onSelect(segment.id)}
            onKeyDown={(event) => handleKeyDown(event, segment.id)}
            className={
              selectedId === segment.id
                ? "cursor-pointer rounded bg-brand-200 px-0.5"
                : "cursor-pointer rounded bg-honey-100 px-0.5"
            }
          >
            {segment.text}
          </mark>
        ) : (
          <span key={`text-${index}`}>{segment.text}</span>
        ),
      )}
      {body.length === 0 && <span className="text-ink-500">（空正文）</span>}
    </div>
  );
}
