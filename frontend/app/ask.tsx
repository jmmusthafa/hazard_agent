"use client";

import { useState } from "react";
import { askAgent, label } from "@/lib/api";

type Entry = {
  question: string;
  tools: string[];
  notices: string[];
  answer?: string;
  error?: string;
};

const EXAMPLES = ["Any warnings near San Francisco today?", "Are any US volcanoes active right now?"];

/** "feeds_get_air_quality" -> "Air quality" */
const toolLabel = (name: string) => label(name.replace(/^(feeds_get|wems_check)_/, ""));

export function Ask() {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(question: string) {
    const text = question.trim();
    if (!text || busy) return;
    setBusy(true);
    setDraft("");
    setEntries((all) => [{ question: text, tools: [], notices: [] }, ...all]);
    const update = (change: (entry: Entry) => Entry) =>
      setEntries(([first, ...rest]) => [change(first), ...rest]);
    try {
      let finished = false;
      for await (const event of askAgent(text)) {
        if (event.type === "tool") {
          const tool = toolLabel(event.text);
          update((e) => (e.tools.includes(tool) ? e : { ...e, tools: [...e.tools, tool] }));
        } else if (event.type === "notice") {
          update((e) => ({ ...e, notices: [...e.notices, event.text] }));
        } else {
          finished = true;
          update((e) => ({ ...e, [event.type]: event.text }));
        }
      }
      if (!finished) throw new Error("ended early");
    } catch {
      update((e) => ({ ...e, error: "The connection to the backend was lost. Try again." }));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="min-w-0 lg:sticky lg:top-8 lg:self-start">
      <h2 className="text-lg font-semibold">Ask the agent</h2>
      <form
        className="mt-3"
        onSubmit={(event) => {
          event.preventDefault();
          submit(draft);
        }}
      >
        <label htmlFor="question" className="text-sm text-muted">
          Each place is checked live, so an answer can take half a minute.
        </label>
        <textarea
          id="question"
          rows={3}
          maxLength={2000}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault();
              submit(draft);
            }
          }}
          className="mt-2 w-full resize-y rounded-md border border-line bg-card p-3"
        />
        <button
          type="submit"
          disabled={busy || !draft.trim()}
          className="mt-2 min-h-11 w-full rounded-md bg-accent px-4 font-medium text-accent-ink disabled:opacity-60"
        >
          {busy ? "Checking sources…" : "Ask"}
        </button>
      </form>

      {entries.length === 0 && (
        <ul className="mt-4 space-y-2">
          {EXAMPLES.map((example) => (
            <li key={example}>
              <button
                type="button"
                onClick={() => submit(example)}
                className="min-h-11 text-left text-accent underline underline-offset-2"
              >
                {example}
              </button>
            </li>
          ))}
        </ul>
      )}

      <ol className="mt-4 space-y-4 lg:max-h-[60vh] lg:overflow-y-auto" aria-live="polite">
        {entries.map((entry, i) => (
          <li key={entries.length - i} className="rounded-lg border border-line bg-card p-4">
            <p className="font-medium">{entry.question}</p>
            {entry.tools.length > 0 && (
              <p className="mt-2 text-sm text-muted">Checked: {entry.tools.join(", ")}</p>
            )}
            {entry.notices.map((notice) => (
              <p key={notice} className="mt-2 text-sm text-watch">
                {notice}
              </p>
            ))}
            {entry.answer && <p className="mt-2 whitespace-pre-line">{entry.answer}</p>}
            {entry.error && <p className="mt-2 text-warning">{entry.error}</p>}
          </li>
        ))}
      </ol>
    </section>
  );
}
