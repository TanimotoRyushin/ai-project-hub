"use client";

import { type FormEvent, useState } from "react";
import { envelope, request } from "./request";
import { type Props, today, useEntry } from "./work";

type Rule = {
  id: string; etag: string; name: string; unit: "day" | "week" | "month"; interval: number; weekdays: number[];
  anchor_date: string; end_date: string | null; enabled: boolean; last_evaluated_date: string | null;
  template: { title: string; due_offset_days?: number | null };
};
type Bucket = { key: string; label?: string; actual_minutes: number; estimate_minutes: number };
type Summary = { buckets: Bucket[]; total_minutes: number; group_by: string };

const units = { day: "日", week: "週", month: "か月" };
const weekdayNames = ["月", "火", "水", "木", "金", "土", "日"];

function describe(rule: Rule) {
  const days = rule.unit === "week" && rule.weekdays.length ? "（" + rule.weekdays.map(d => weekdayNames[d - 1]).join("・") + "）" : "";
  return `${rule.interval}${units[rule.unit]}ごと${days} · ${rule.anchor_date}から${rule.end_date ? rule.end_date + "まで" : ""}`;
}

export function RecurringTasks(props: Props & { writable: boolean; projectId: string; refresh: () => void }) {
  const { run, save, busy, feedback, setNotice } = useEntry(props);
  const [rules, setRules] = useState<Rule[]>();
  const [unit, setUnit] = useState<Rule["unit"]>("week");

  async function load() {
    setRules((await envelope<Rule[]>(await props.token(), props.base + "/recurring-tasks?limit=100")).data);
  }

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const element = event.currentTarget;
    const form = new FormData(element);
    const offset = String(form.get("offset") ?? "");
    void run(async () => {
      await save("/recurring-tasks", {
        name: form.get("title"), unit, interval: Number(form.get("interval")), anchor_date: form.get("anchor"),
        end_date: form.get("end") || null,
        weekdays: unit === "week" ? form.getAll("weekday").map(Number) : [],
        template: { title: form.get("title"), project_id: props.projectId || null,
          due_offset_days: offset === "" ? null : Number(offset) },
      });
      element.reset(); await load(); setNotice("繰り返し設定を保存しました。");
    });
  }

  return <details className="panel work-panel" onToggle={e => {
    if ((e.target as HTMLDetailsElement).open && !rules) void run(load);
  }}>
    <summary>繰り返しタスク</summary>
    <p>毎日の定期処理で、その日までの予定分のタスクを作成します。同じ日の分は何度実行しても1件です。</p>
    {feedback}
    {rules?.length === 0 && <p>繰り返し設定はまだありません。</p>}
    <ul className="rule-list">{rules?.map(rule => <li key={rule.id + rule.etag}>
      <strong>{rule.name}</strong> {describe(rule)} · {rule.enabled ? "有効" : "停止中"}
      {rule.last_evaluated_date && <> · {rule.last_evaluated_date}まで作成済み</>}
      {props.writable && <button className="secondary" disabled={busy} onClick={() => run(async () => {
        await request(await props.token(), props.base + "/recurring-tasks/" + rule.id, {
          method: "PATCH", headers: { "If-Match": rule.etag }, body: JSON.stringify({ enabled: !rule.enabled }) });
        await load(); setNotice(rule.enabled ? "停止しました。" : "再開しました。");
      })}>{rule.enabled ? "停止" : "再開"}</button>}
    </li>)}</ul>
    {props.writable && <>
      <button className="secondary" disabled={busy} onClick={() => run(async () => {
        const result = await save<{ created_task_ids: string[] }>("/recurring-tasks/generate", {});
        await load(); props.refresh(); setNotice("今日までの分として " + result.created_task_ids.length + "件を作成しました。");
      })}>今日までの分を作成</button>
      <form className="work-form" onSubmit={create}>
        <label>タスク名<input name="title" required maxLength={120} disabled={busy}/></label>
        <label>単位<select value={unit} disabled={busy} onChange={e => setUnit(e.target.value as Rule["unit"])}>
          <option value="day">日</option><option value="week">週</option><option value="month">月</option></select></label>
        <label>間隔<input name="interval" type="number" min={1} max={366} defaultValue={1} required disabled={busy}/></label>
        <label>開始日<input name="anchor" type="date" required defaultValue={today(props.timezone)} disabled={busy}/></label>
        <label>終了日（任意）<input name="end" type="date" disabled={busy}/></label>
        <label>期限（作成日の何日後、任意）<input name="offset" type="number" min={0} max={365} disabled={busy}/></label>
        {unit === "week" && <fieldset className="weekdays" disabled={busy}><legend>曜日（未選択なら開始日の曜日）</legend>
          {weekdayNames.map((name, index) => <label key={name}><input type="checkbox" name="weekday" value={index + 1}/>{name}</label>)}
        </fieldset>}
        {unit === "month" && <p>月末より後の日付を開始日にした場合、短い月は月末に作成します。</p>}
        <button disabled={busy}>繰り返しを追加</button>
      </form>
    </>}
  </details>;
}

export function TimeSummary(props: Props & { projectId: string }) {
  const { run, busy, feedback } = useEntry(props);
  const [summary, setSummary] = useState<Summary>();
  const start = today(props.timezone).slice(0, 8) + "01";
  return <details className="panel work-panel">
    <summary>作業時間の集計</summary>
    <form className="work-form" onSubmit={event => {
      event.preventDefault();
      const form = new FormData(event.currentTarget);
      const params = new URLSearchParams({ start_date: String(form.get("start")), end_date: String(form.get("end")),
        group_by: String(form.get("group")) });
      if (props.projectId) params.set("project_id", props.projectId);
      void run(async () => setSummary(await request<Summary>(await props.token(), props.base + "/time-entries/summary?" + params)));
    }}>
      <label>開始日<input type="date" name="start" required defaultValue={start} disabled={busy}/></label>
      <label>終了日（この日を含まない）<input type="date" name="end" required defaultValue={today(props.timezone)} disabled={busy}/></label>
      <label>集計単位<select name="group" disabled={busy}>
        <option value="day">日</option><option value="week">週</option><option value="month">月</option>
        <option value="project">プロジェクト</option><option value="task">タスク</option></select></label>
      <button disabled={busy}>集計する</button>
      {props.projectId && <p>選択中のプロジェクトだけを集計します。</p>}
    </form>
    {feedback}
    {summary && <table className="summary-table">
      <thead><tr><th>区分</th><th>実績（分）</th>{["project", "task"].includes(summary.group_by) && <th>見積もり（分）</th>}</tr></thead>
      <tbody>{summary.buckets.map(bucket => <tr key={bucket.key}>
        <td>{bucket.label ?? bucket.key}</td><td>{bucket.actual_minutes}</td>
        {["project", "task"].includes(summary.group_by) && <td>{bucket.estimate_minutes}</td>}
      </tr>)}</tbody>
      <tfoot><tr><th>合計</th><th>{summary.total_minutes}</th></tr></tfoot>
    </table>}
  </details>;
}
