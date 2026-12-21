"use client";

import { useRef, useState } from "react";
import { type Credential, envelope, request } from "./request";

export type Props = { base: string; token: () => Promise<Credential>; timezone: string };
type Stats = {
  kind: string; start_date: string; end_date: string; completed: string[];
  work: string[]; unresolved: string[]; next_actions: string[]; in_progress: string[]; actual_minutes: number; counts_hash: string;
  draft: string;
};
type Report = { id: string; etag: string; author_id: string; title: string; body: string; start_date: string };
export const today = (timeZone: string) => new Intl.DateTimeFormat("sv-SE", { timeZone }).format(new Date());
const explain = (err: unknown) => err instanceof Error ? err.message : "通信に失敗しました。";

export function useEntry({ base, token }: Props) {
  const pending = useRef({ body: "", key: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  async function run(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true); setError(""); setNotice("");
    try { await action(); }
    catch (err) { setError(explain(err)); }
    finally { setBusy(false); }
  }
  async function save<T>(path: string, data: object) {
    const body = JSON.stringify(data);
    // Reuse the key only to retry the same request; another path or body gets a new key.
    if (pending.current.body !== path + body) pending.current = { body: path + body, key: crypto.randomUUID() };
    const result = await request<T>(await token(), base + path, {
      method: "POST", body, headers: { "Idempotency-Key": pending.current.key },
    });
    pending.current.body = "";
    return result;
  }
  const feedback = error ? <p role="alert" className="notice error">{error}</p> :
    notice && <p role="status">{notice}</p>;
  return { run, save, busy, feedback, setNotice };
}

export function TimeEntry(props: Props & { task: string }) {
  const { run, save, busy, feedback, setNotice } = useEntry(props);
  return <form className="work-form" onSubmit={event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    void run(async () => {
      await save("/time-entries", { task_id: props.task, minutes: Number(data.get("minutes")),
        work_date: data.get("work_date"), description: data.get("description") });
      form.reset(); setNotice("作業時間を記録しました。");
    });
  }}>
    <label>作業日<input type="date" name="work_date" required defaultValue={today(props.timezone)} disabled={busy}/></label>
    <label>作業時間（分）<input type="number" name="minutes" required min={1} max={1440} disabled={busy}/></label>
    <label>作業メモ<input name="description" maxLength={1000} disabled={busy}/></label>
    <button className="secondary" disabled={busy}>時間を記録</button>
    {feedback}
  </form>;
}

export function Reports(props: Props & { writable: boolean; role: string; userId: string }) {
  const { run, save, busy, feedback, setNotice } = useEntry(props);
  const [stats, setStats] = useState<Stats>();
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [history, setHistory] = useState<Report[]>();
  const [cursor, setCursor] = useState<string | null>();
  const [saved, setSaved] = useState(false);
  const [dirty, setDirty] = useState(false);

  async function read(after?: string) {
    const page = await envelope<Report[]>(await props.token(), props.base + "/reports" +
      (after ? "?cursor=" + encodeURIComponent(after) : ""));
    setHistory(previous => after ? [...(previous ?? []), ...page.data] : page.data);
    setCursor(page.next_cursor);
  }

  return <details className="panel work-panel">
    <summary>日報・週報</summary>
    <p>期間内に完了したタスクと、現在進行中のタスクをプロジェクトごとにまとめます。週報は開始日から7日間です。本文は保存前に自由に書き換えられます。</p>
    <form className="work-form" onSubmit={event => {
      event.preventDefault();
      const form = new FormData(event.currentTarget);
      if (dirty && !window.confirm("編集した本文とタイトルを新しい集計で置き換えますか？")) return;
      void run(async () => {
        const next = await request<Stats>(await props.token(),
          props.base + "/reports/context?kind=" + form.get("kind") + "&start_date=" + form.get("start"));
        const label = next.kind === "daily" ? "日報" : "週報";
        setStats(next); setTitle(label + " " + next.start_date); setSaved(false); setDirty(false);
        // Grouped by project by the API: "<project>:" then " - <task>【完了】" / " - <task>【進行中】".
        setBody(next.draft);
      });
    }}>
      <label>報告の種類<select name="kind" disabled={busy}><option value="daily">日報</option><option value="weekly">週報</option></select></label>
      <label>集計開始日<input type="date" name="start" required defaultValue={today(props.timezone)} disabled={busy}/></label>
      <button disabled={busy}>集計する</button>
    </form>
    {stats && <form className="report-draft" onSubmit={event => {
      event.preventDefault();
      void run(async () => {
        await save("/reports", { kind: stats.kind, start_date: stats.start_date, counts_hash: stats.counts_hash, title, body });
        setSaved(true); setDirty(false); setHistory(undefined); setCursor(null); setNotice("報告を保存しました。");
      });
    }}>
      <strong>{stats.start_date}から{stats.kind === "daily" ? "1日" : "7日"} · 完了 {stats.completed.length}件 · {stats.actual_minutes}分</strong>
      <label>報告タイトル<input value={title} required maxLength={120} disabled={busy || saved || !props.writable}
        onChange={e => { setTitle(e.target.value); setDirty(true); }}/></label>
      <label>報告本文<textarea value={body} required readOnly={busy || saved || !props.writable}
        onChange={e => { setBody(e.target.value); setDirty(true); }}/></label>
      {body.length > 16000 && <p>保存するには16,000文字以内に短くしてください。</p>}
      {props.writable && <button disabled={busy || saved || body.length > 16000}>報告を保存</button>}
    </form>}
    {feedback}
    <button className="secondary" disabled={busy} onClick={() => run(() => read())}>保存済みの報告を表示</button>
    {history?.length === 0 && <p>保存済みの報告はありません。</p>}
    {history?.map(report => <details key={report.id + report.etag}><summary>{report.start_date} · {report.title}</summary>
      <p className="report-body">{report.body}</p>
      {props.writable && (props.role !== "member" || report.author_id === props.userId) &&
        <details><summary>報告を編集</summary>
          <form className="report-draft" onSubmit={event => {
            event.preventDefault();
            const form = new FormData(event.currentTarget);
            void run(async () => {
              const updated = await request<Report>(await props.token(), props.base + "/reports/" + report.id, {
                method: "PATCH", headers: { "If-Match": report.etag },
                body: JSON.stringify({ title: form.get("title"), body: form.get("body") }),
              });
              setHistory(items => items?.map(item => item.id === updated.id ? updated : item));
              setNotice("報告を更新しました。");
            });
          }}>
            <label>保存済みタイトル<input name="title" required disabled={busy} maxLength={120} defaultValue={report.title}/></label>
            <label>保存済み本文<textarea name="body" required disabled={busy} maxLength={16000} defaultValue={report.body}/></label>
            <button disabled={busy}>報告を更新</button>
          </form>
        </details>}
    </details>)}
    {cursor && <button disabled={busy} onClick={() => run(() => read(cursor))}>さらに表示</button>}
  </details>;
}

type Imported = { title: string; status_key: string; completion_day: string | null };

export function CsvImport(props: Props & { name: string; refresh: () => void }) {
  const { run, busy, feedback, setNotice } = useEntry(props);
  const [plan, setPlan] = useState<Record<string, Imported>>();
  const [onlyOpen, setOnlyOpen] = useState(false);
  const [processed, setProcessed] = useState(0);
  const items = Object.entries(plan ?? {}).filter(([, row]) => !onlyOpen || row.status_key !== "done");
  const done = items.filter(([, row]) => row.status_key === "done");
  const missing = done.filter(([, row]) => !row.completion_day).length;
  return <details className="panel work-panel">
    <summary>CSVからタスクを取り込む</summary>
    <p>「タスク一覧」のUTF-8のCSVを選択してください。登録先は「{props.name}」の未所属です。元のファイルは変更しません。</p>
    <label>タスク一覧のCSV<input type="file" accept=".csv" disabled={busy} onChange={e => {
      const file = e.target.files?.[0];
      e.target.value = ""; setPlan(undefined); setProcessed(0);
      if (file) void run(async () => {
        if (file.size > 4000000) throw new Error("CSVは4MB以内にしてください。");
        const content = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
        const preview = await request<Record<string, Imported>>(await props.token(), props.base + "/tasks/import/preview",
          { method: "POST", body: JSON.stringify(content) });
        setPlan(preview);
      });
    }} /></label>
    {plan && <>
      <label>取り込み範囲<select disabled={busy} value={onlyOpen ? "open" : "all"} onChange={e => {
        setOnlyOpen(e.target.value === "open"); setProcessed(0);
      }}><option value="all">全件</option><option value="open">未完了のみ</option></select></label>
      <p>対象 {items.length}件 · 完了 {done.length}件 · 完了日なしの完了タスク {missing}件</p>
      <p>完了日は現地正午、日付がなければ取り込み時刻を使います。保留は未着手として元の状態を説明に残します。変更した行は別タスクになります。</p>
      <ul>{items.slice(0, 5).map(([key, task]) => <li key={key}>{task.title}</li>)}</ul>
      <button disabled={busy || !items.length} onClick={() => {
        if (!window.confirm(props.name + " に " + items.length + "件を取り込みますか？")) return;
        void run(async () => {
          const auth = await props.token();
          let created = 0;
          try {
            for (let i = 0; i < items.length; i += 50) {
              const result = await request<{ created: number }>(auth, props.base + "/tasks/import", {
                method: "POST", body: JSON.stringify(Object.fromEntries(items.slice(i, i + 50))),
              });
              created += result.created; setProcessed(Math.min(i + 50, items.length));
            }
            setPlan(undefined); setProcessed(0);
            setNotice("新規 " + created + "件、登録済み " + (items.length - created) + "件");
          } finally { props.refresh(); }
        });
      }}>取り込みを実行</button>
      {processed > 0 && <p>{processed}件を確認済み。同じCSVで再実行できます。</p>}
    </>}
    {feedback}
  </details>;
}
