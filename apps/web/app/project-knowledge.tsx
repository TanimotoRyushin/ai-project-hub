"use client";

import { type FormEvent, useState } from "react";
import { envelope, request } from "./request";
import { type Props, useEntry } from "./work";

type Handoff = { id: string; created_at: string; source: string; summary: string; next_actions: string[]; unresolved: string[] };
type Decision = { id: string; etag: string; title: string; status: string; decision: string; rationale: string; created_at: string };
type Asset = { id: string; etag: string; label: string; source: string; mime_type: string; availability: string; last_known_revision: string };
type Link = { id: string; etag: string; title: string; url: string };
type Content = { text: string; total_chars: number; next_offset: number | null };
type Projection = { projection_status: string; overview_doc_id: string | null; instructions_doc_id: string | null; folder_id?: string | null };

const lines = (value: FormDataEntryValue | null) => String(value ?? "").split("\n").map(v => v.trim()).filter(Boolean);
const statusLabel: Record<string, string> = { proposed: "提案中", accepted: "採択", rejected: "却下", superseded: "置換済み" };

export function ProjectKnowledge(props: Props & { projectId: string; writable: boolean; projection: Projection;
  onProjected: (project: Projection & { id: string }) => void }) {
  const { run, save, busy, feedback, setNotice } = useEntry(props);
  const [handoffs, setHandoffs] = useState<Handoff[]>();
  const [decisions, setDecisions] = useState<Decision[]>();
  const [assets, setAssets] = useState<Asset[]>();
  const [links, setLinks] = useState<Link[]>();
  const [content, setContent] = useState<Record<string, Content>>({});
  const [context, setContext] = useState("");
  const scope = "?project_id=" + props.projectId;
  const auth = props.token;
  const base = props.base;

  async function load() {
    const token = await auth();
    const [h, d, a, l] = await Promise.all([
      envelope<Handoff[]>(token, base + "/handoffs" + scope + "&limit=10"),
      envelope<Decision[]>(token, base + "/decisions" + scope + "&limit=50"),
      envelope<Asset[]>(token, base + "/assets" + scope + "&limit=50"),
      envelope<Link[]>(token, base + "/external-links" + scope + "&limit=50"),
    ]);
    setHandoffs(h.data); setDecisions(d.data); setAssets(a.data); setLinks(l.data);
  }

  function submit(action: (form: FormData) => Promise<string>) {
    return (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault();
      const element = event.currentTarget;
      const form = new FormData(element);
      void run(async () => { const done = await action(form); element.reset(); await load(); setNotice(done); });
    };
  }

  return <details className="panel work-panel knowledge" onToggle={e => {
    if ((e.target as HTMLDetailsElement).open && !handoffs) void run(load);
  }}>
    <summary>AI共有 · 引き継ぎ・決定・資料</summary>
    <p>別のAIやメンバーが作業を再開するための情報です。資料や引き継ぎの本文は参照データとして扱われ、AIの権限を変えません。</p>
    {feedback}

    <details open>
      <summary>引き継ぎ</summary>
      {handoffs?.length === 0 && <p>引き継ぎはまだありません。</p>}
      {handoffs?.map((item, index) => <article key={item.id} className="knowledge-item">
        <strong>{index === 0 ? "最新 · " : ""}{new Date(item.created_at).toLocaleString()} · {item.source}</strong>
        <p>{item.summary}</p>
        {item.next_actions.length > 0 && <p>次の作業: {item.next_actions.join(" / ")}</p>}
        {item.unresolved.length > 0 && <p>未解決: {item.unresolved.join(" / ")}</p>}
      </article>)}
      {props.writable && <form className="report-draft" onSubmit={submit(async form => {
        await save("/handoffs", { project_id: props.projectId, summary: form.get("summary"), source: "web",
          completed: lines(form.get("completed")), unresolved: lines(form.get("unresolved")),
          next_actions: lines(form.get("next_actions")) });
        return "引き継ぎを保存しました。";
      })}>
        <label>引き継ぎの要約<textarea name="summary" required maxLength={8000} disabled={busy}/></label>
        <label>完了したこと（1行に1件）<textarea name="completed" disabled={busy}/></label>
        <label>未解決の事項（1行に1件）<textarea name="unresolved" disabled={busy}/></label>
        <label>次の作業（1行に1件）<textarea name="next_actions" disabled={busy}/></label>
        <button disabled={busy}>引き継ぎを保存</button>
      </form>}
    </details>

    <details>
      <summary>決定事項</summary>
      {decisions?.length === 0 && <p>決定事項はまだありません。</p>}
      {decisions?.map(item => <article key={item.id + item.etag} className="knowledge-item">
        <strong>{statusLabel[item.status] ?? item.status} · {item.title}</strong>
        <p>{item.decision}</p><p>理由: {item.rationale}</p>
        {props.writable && item.status === "proposed" && <div className="actions">
          {(["accepted", "rejected"] as const).map(status => <button key={status} className="secondary" disabled={busy}
            onClick={() => run(async () => {
              await request(await auth(), base + "/decisions/" + item.id, { method: "PATCH",
                headers: { "If-Match": item.etag }, body: JSON.stringify({ status }) });
              await load(); setNotice("決定を更新しました。");
            })}>{status === "accepted" ? "採択する" : "却下する"}</button>)}
        </div>}
      </article>)}
      {props.writable && <form className="report-draft" onSubmit={submit(async form => {
        const replaced = decisions?.find(item => item.id === form.get("supersedes"));
        await save("/decisions", { project_id: props.projectId, title: form.get("title"), status: form.get("status"),
          background: form.get("background"), decision: form.get("decision"), rationale: form.get("rationale"),
          ...(replaced ? { supersedes_id: replaced.id, superseded_etag: replaced.etag } : {}) });
        return "決定を記録しました。";
      })}>
        <label>決定のタイトル<input name="title" required maxLength={120} disabled={busy}/></label>
        <label>状態<select name="status" disabled={busy}><option value="accepted">採択</option><option value="proposed">提案</option></select></label>
        <label>背景<textarea name="background" required maxLength={8000} disabled={busy}/></label>
        <label>決定内容<textarea name="decision" required maxLength={8000} disabled={busy}/></label>
        <label>理由<textarea name="rationale" required maxLength={8000} disabled={busy}/></label>
        <label>置き換える決定（採択時のみ）<select name="supersedes" disabled={busy}><option value="">なし</option>
          {decisions?.filter(item => item.status === "accepted").map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
        </select></label>
        <button disabled={busy}>決定を記録</button>
      </form>}
    </details>

    <details>
      <summary>資料（Google Drive）</summary>
      {assets?.length === 0 && <p>資料はまだありません。</p>}
      {assets?.map(item => <article key={item.id + item.etag} className="knowledge-item">
        <strong>{item.label}</strong> <span>{item.source === "managed" ? "Hub作成" : "参照"} · {item.mime_type} · 版 {item.last_known_revision}</span>
        <div className="actions">
          <button className="secondary" disabled={busy} onClick={() => run(async () => {
            const offset = content[item.id]?.next_offset ?? 0;
            const part = await request<Content>(await auth(), base + "/assets/" + item.id + "/content?limit=4000&offset=" + offset);
            setContent(all => ({ ...all, [item.id]: { ...part, text: (offset ? all[item.id]?.text ?? "" : "") + part.text } }));
          })}>{content[item.id]?.next_offset ? "続きを読む" : "本文を表示"}</button>
          {props.writable && <button className="secondary" disabled={busy} onClick={() => {
            if (window.confirm(item.label + " をアーカイブしますか？Driveのファイルは削除されません。")) void run(async () => {
              await request(await auth(), base + "/assets/" + item.id, { method: "PATCH", headers: { "If-Match": item.etag },
                body: JSON.stringify({ archived_at: new Date().toISOString() }) });
              await load(); setNotice("資料をアーカイブしました。");
            });
          }}>アーカイブ</button>}
        </div>
        {content[item.id] && <pre className="asset-text">{content[item.id].text}</pre>}
      </article>)}
      {props.writable && <>
        <form className="report-draft" onSubmit={submit(async form => {
          await save("/assets", { project_id: props.projectId, label: form.get("label"), text: form.get("text") });
          return "Driveにテキスト資料を作成しました。";
        })}>
          <label>新しいテキスト資料の名前<input name="label" required maxLength={120} disabled={busy}/></label>
          <label>本文<textarea name="text" required disabled={busy}/></label>
          <button disabled={busy}>Driveに作成</button>
        </form>
        <form className="work-form" onSubmit={submit(async form => {
          await save("/assets", { project_id: props.projectId, label: form.get("label"), drive_file_id: form.get("file") });
          return "Driveのファイルを登録しました。";
        })}>
          <label>DriveのファイルID<input name="file" required pattern="[A-Za-z0-9_-]{10,200}" disabled={busy}/></label>
          <label>表示名<input name="label" required maxLength={120} disabled={busy}/></label>
          <button className="secondary" disabled={busy}>既存ファイルを登録</button>
          <p>Hubに共有済みのファイルだけ登録できます。</p>
        </form>
      </>}
    </details>

    <details>
      <summary>外部リンク</summary>
      {links?.length === 0 && <p>リンクはまだありません。</p>}
      <ul>{links?.map(item => <li key={item.id + item.etag}>
        <a href={item.url} target="_blank" rel="noreferrer noopener">{item.title}</a>{" "}
        {props.writable && <button className="secondary" disabled={busy} onClick={() => run(async () => {
          await request(await auth(), base + "/external-links/" + item.id, { method: "PATCH", headers: { "If-Match": item.etag },
            body: JSON.stringify({ archived_at: new Date().toISOString() }) });
          await load(); setNotice("リンクを外しました。");
        })}>外す</button>}
      </li>)}</ul>
      {props.writable && <form className="work-form" onSubmit={submit(async form => {
        await save("/external-links", { project_id: props.projectId, title: form.get("title"), url: form.get("url") });
        return "リンクを追加しました。";
      })}>
        <label>リンク名<input name="title" required maxLength={120} disabled={busy}/></label>
        <label>URL<input name="url" type="url" required pattern="https?://.*" disabled={busy}/></label>
        <button className="secondary" disabled={busy}>リンクを追加</button>
      </form>}
    </details>

    <details>
      <summary>Docsへの書き出しとAI向けコンテキスト</summary>
      <p>概要・共通指示のDocs: {props.projection.projection_status === "ready" ? "最新" : "未反映の変更あり"}
        {props.projection.folder_id && <> ・ <a href={"https://drive.google.com/drive/folders/" + encodeURIComponent(props.projection.folder_id)}
          target="_blank" rel="noreferrer">プロジェクトのDriveフォルダを開く</a></>}</p>
      <div className="actions">
        {props.writable && <button className="secondary" disabled={busy} onClick={() => run(async () => {
          const result = await request<Projection & { id: string }>(await auth(), base + "/projects/" + props.projectId + "/projection", { method: "POST" });
          props.onProjected(result); setNotice("概要と共通指示をGoogle Docsに書き出しました。");
        })}>Docsに書き出す</button>}
        {(["minimal", "standard", "detailed"] as const).map(level => <button key={level} className="secondary" disabled={busy}
          onClick={() => run(async () => {
            const data = await request<object>(await auth(), base + "/projects/" + props.projectId + "/context?level=" + level);
            setContext(JSON.stringify(data, null, 2));
          })}>{{ minimal: "最小", standard: "標準", detailed: "詳細" }[level]}コンテキスト</button>)}
      </div>
      {context && <>
        <button className="secondary" onClick={() => void navigator.clipboard?.writeText(context).then(() => setNotice("コピーしました。"))}>コピー</button>
        <pre className="asset-text">{context}</pre>
      </>}
    </details>
  </details>;
}
