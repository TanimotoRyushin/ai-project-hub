"use client";

import { useState } from "react";
import { envelope, request } from "./request";
import { type Props, useEntry } from "./work";

type Finding = { entity_type: string; entity_id: string | null; reason: string; message: string; conflict_id: string };
type Check = { dry_run: boolean; checked_rows: number; findings: Finding[]; new_conflicts: string[] };
type Conflict = { id: string; entity_type: string; entity_id: string | null; reason: string; observed_at: string; status: string };
type Detail = Conflict & { baseline: Record<string, unknown> | null; live: Record<string, unknown> | null; current_hash: string };

const reasons: Record<string, string> = {
  stale_write: "Hubの外で変更", duplicate_id: "IDの重複", broken_reference: "参照切れ", invalid_value: "不正な値",
  ambiguous_write: "書き込み結果が不明", structure_changed: "シート構造の変更",
};
const hidden = new Set(["id", "created_at", "updated_at", "version", "content_hash"]);

function Diff({ detail }: { detail: Detail }) {
  const keys = [...new Set([...Object.keys(detail.baseline ?? {}), ...Object.keys(detail.live ?? {})])]
    .filter(key => !hidden.has(key) && JSON.stringify(detail.baseline?.[key]) !== JSON.stringify(detail.live?.[key]));
  if (!keys.length) return <p>前回の値との差はありません。</p>;
  return <table className="summary-table"><thead><tr><th>項目</th><th>Hubが最後に保存した値</th><th>現在のシートの値</th></tr></thead>
    <tbody>{keys.map(key => <tr key={key}><td>{key}</td><td>{String(detail.baseline?.[key] ?? "（なし）")}</td>
      <td>{String(detail.live?.[key] ?? "（なし）")}</td></tr>)}</tbody></table>;
}

export function DataRepair(props: Props) {
  const { run, save, busy, feedback, setNotice } = useEntry(props);
  const [check, setCheck] = useState<Check>();
  const [conflicts, setConflicts] = useState<Conflict[]>();
  const [detail, setDetail] = useState<Detail>();

  async function load() {
    setConflicts((await envelope<Conflict[]>(await props.token(), props.base + "/sync-conflicts?status=open&limit=100")).data);
  }

  async function resolve(choice: "accept_current" | "restore_baseline" | "dismiss") {
    if (!detail) return;
    const label = { accept_current: "現在のシートの値を正として取り込み", restore_baseline: "Hubが最後に保存した値に戻し",
      dismiss: "変更せずに閉じ" }[choice];
    if (!window.confirm(label + "ます。よろしいですか？")) return;
    await run(async () => {
      await request(await props.token(), props.base + "/sync-conflicts/" + detail.id + "/resolve", {
        method: "POST", body: JSON.stringify({ choice, expected_current_hash: detail.current_hash }) });
      setDetail(undefined); await load(); setNotice("競合を解消しました。");
    });
  }

  return <details className="panel work-panel" onToggle={e => {
    if ((e.target as HTMLDetailsElement).open && !conflicts) void run(load);
  }}>
    <summary>データの整合性（管理者）</summary>
    <p>Sheetsで直接編集された行、重複したID、参照切れ、不正な値を検出します。確認だけなら何も書き込みません。</p>
    <div className="actions">
      <button className="secondary" disabled={busy} onClick={() => run(async () => {
        setCheck(await save<Check>("/reconcile?dry_run=true", {}));
      })}>確認する（書き込みなし）</button>
      <button disabled={busy || !check?.findings.length} onClick={() => run(async () => {
        const result = await save<Check>("/reconcile?dry_run=false", {});
        setCheck(result); await load(); setNotice(result.new_conflicts.length + "件を競合として記録しました。");
      })}>検出結果を記録</button>
    </div>
    {feedback}
    {check && <p role="status">{check.checked_rows}行を確認 · 検出 {check.findings.length}件</p>}
    {check?.findings.slice(0, 20).map(f => <p key={f.conflict_id}>{f.entity_type} · {reasons[f.reason] ?? f.reason} · {f.message}</p>)}
    <h3>未解決の競合</h3>
    {conflicts?.length === 0 && <p>未解決の競合はありません。</p>}
    <ul>{conflicts?.map(item => <li key={item.id}>
      <button className="secondary" disabled={busy} onClick={() => run(async () => {
        setDetail(await request<Detail>(await props.token(), props.base + "/sync-conflicts/" + item.id));
      })}>{item.entity_type} · {reasons[item.reason] ?? item.reason}</button> {new Date(item.observed_at).toLocaleString()}
    </li>)}</ul>
    {detail && <section className="knowledge-item" aria-label="競合の詳細">
      <strong>{detail.entity_type} {detail.entity_id} · {reasons[detail.reason] ?? detail.reason}</strong>
      {detail.live === null && <p>対象の行が見つからないか重複しています。Sheetsで重複を解消してから閉じてください。</p>}
      <Diff detail={detail}/>
      <div className="actions">
        {detail.live && <button disabled={busy} onClick={() => void resolve("accept_current")}>シートの値を採用</button>}
        {detail.live && detail.baseline && <button disabled={busy} onClick={() => void resolve("restore_baseline")}>前回の値に戻す</button>}
        <button className="secondary" disabled={busy} onClick={() => void resolve("dismiss")}>変更せずに閉じる</button>
      </div>
    </section>}
  </details>;
}
