"use client";

import { useEffect, useRef, useState } from "react";
import type { Settings, Task } from "./kanban";
import { type Credential, request } from "./request";

type Tag = { id: string; name: string; color: string };
type Choices = { tasks: Pick<Task, "id" | "title">[]; tags: Tag[] };
type Props = {
  base: string; token: () => Promise<Credential>; task: Task; settings: Settings | null;
  change: (patch: Partial<Task>) => void; busy: boolean; setBusy: (busy: boolean) => void;
};

export function TaskOptions({ base, token, task, settings, change, busy, setBusy }: Props) {
  const [choices, setChoices] = useState<Choices>();
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [name, setName] = useState("");
  const draft = useRef({ name: "", key: "" });
  useEffect(() => {
    const controller = new AbortController();
    setError("");
    token().then(auth => request<Choices>(auth, base + "/task-options", { signal: controller.signal }))
      .then(value => { if (!controller.signal.aborted) setChoices(value); })
      .catch(() => { if (!controller.signal.aborted) setError("親タスクとタグを取得できませんでした。"); });
    return () => controller.abort();
  }, [base, token, revision]);

  async function addTag() {
    const value = name.trim();
    if (!value || busy) return;
    if (draft.current.name !== value) draft.current = { name: value, key: crypto.randomUUID() };
    setBusy(true); setError("");
    try {
      const tag = await request<Tag>(await token(), base + "/tags", {
        method: "POST", body: JSON.stringify({ name: value }), headers: { "Idempotency-Key": draft.current.key },
      });
      setChoices(current => current && { ...current, tags: [...current.tags.filter(t => t.id !== tag.id), tag] });
      change({ tag_ids: [...new Set([...task.tag_ids, tag.id])] });
      setName(""); draft.current.name = "";
    } catch (err) { setError(err instanceof Error ? err.message : "タグの作成に失敗しました。"); }
    finally { setBusy(false); }
  }

  return <>
    <label>見積もり（分）<input type="number" min={0} value={task.estimate_minutes ?? ""}
      onChange={e => change({ estimate_minutes: e.target.value ? Number(e.target.value) : null })}/></label>
    {settings && <label>優先度<select value={task.priority_key} onChange={e => change({ priority_key: e.target.value })}>
      {settings.priorities.map(p => <option key={p.key} value={p.key}>{p.label}</option>)}
    </select></label>}
    {error && <div role="alert">{error} <button type="button" className="secondary" onClick={() => setRevision(v => v + 1)}>再取得</button></div>}
    {choices && <>
      <label>親タスク<select value={task.parent_id ?? ""} onChange={e => change({ parent_id: e.target.value || null })}>
        <option value="">なし</option>
        {task.parent_id && !choices.tasks.some(t => t.id === task.parent_id) && <option value={task.parent_id}>現在の親タスク</option>}
        {choices.tasks.filter(t => t.id !== task.id).map(t => <option key={t.id} value={t.id}>{t.title}</option>)}
      </select></label>
      <fieldset className="tag-picker" disabled={busy}>
        <legend>タグ</legend>
        {choices.tags.map(tag => <label key={tag.id}>
          <input type="checkbox" checked={task.tag_ids.includes(tag.id)} onChange={e => change({
            tag_ids: e.target.checked ? [...task.tag_ids, tag.id] : task.tag_ids.filter(id => id !== tag.id),
          })}/><span className="status-dot" style={{ backgroundColor: tag.color }}/>{tag.name}
        </label>)}
        <input aria-label="新規タグ名" placeholder="新規タグ名" maxLength={120} value={name}
          onChange={e => setName(e.target.value)} onKeyDown={e => {
            if (e.key === "Enter" && !e.nativeEvent.isComposing) { e.preventDefault(); void addTag(); }
          }}/>
        <button type="button" className="secondary" disabled={!name.trim()} onClick={addTag}>タグを作成して選択</button>
      </fieldset>
    </>}
  </>;
}
