"use client";

import { useState } from "react";
import { type Credential, request } from "./request";

export type Project = {
  id: string; etag: string; name: string; status: string;
  start_date: string | null; target_end_date: string | null;
  summary: string; purpose: string; background: string; instructions: string;
  tech_stack: string[]; goals: string[];
  projection_status: string; overview_doc_id: string | null; instructions_doc_id: string | null;
  folder_id?: string | null;
};

const paragraphs = { summary: "概要", purpose: "目的", background: "背景", instructions: "共通指示" };
const lists = { goals: "ゴール", tech_stack: "使用技術" };

export function ProjectDetails({ project, token, base, writable, saving, setSaving, onSave }: {
  project: Project; token: () => Promise<Credential>; base: string; writable: boolean;
  saving: boolean; setSaving: (value: boolean) => void; onSave: (result: Project) => void;
}) {
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  const [draft, setDraft] = useState(project);
  const [dirty, setDirty] = useState(false);
  const current = dirty ? draft : project;

  async function save(form: FormData) {
    const changes = Object.fromEntries(form);
    const lines = (key: string) => String(form.get(key)).split("\n").map(line => line.trim()).filter(Boolean);
    setSaving(true); setError("");
    try {
      const result = await request<Project>(await token(), base + "/projects/" + current.id, {
        method: "PATCH", headers: { "If-Match": current.etag },
        body: JSON.stringify({ ...changes, goals: lines("goals"), tech_stack: lines("tech_stack"),
          start_date: changes.start_date || null, target_end_date: changes.target_end_date || null }),
      });
      onSave(result); setSaved(true); setDirty(false);
    } catch (err) { setError(err instanceof Error ? err.message : "プロジェクトを保存できませんでした。"); }
    finally { setSaving(false); }
  }

  return <details className="panel work-panel">
    <summary>プロジェクト詳細 · {project.name}</summary>
    <form key={current.etag} onChange={() => {
      if (!dirty) setDraft(project);
      setDirty(true); setSaved(false);
    }} onSubmit={e => { e.preventDefault(); if (writable && !saving) void save(new FormData(e.currentTarget)); }}>
      <fieldset disabled={!writable || saving} className="project-fields">
        <label>プロジェクト名<input name="name" maxLength={120} defaultValue={current.name} required/></label>
        <label>プロジェクトの状態<select name="status" defaultValue={current.status}>
          <option value="planned">計画中</option><option value="active">進行中</option>
          <option value="paused">休止中</option><option value="completed">完了</option>
        </select></label>
        <label>開始日<input type="date" name="start_date" defaultValue={current.start_date ?? ""}/></label>
        <label>終了予定日<input type="date" name="target_end_date" defaultValue={current.target_end_date ?? ""}/></label>
        {(Object.keys(paragraphs) as (keyof typeof paragraphs)[]).map(key => <label key={key}>{paragraphs[key]}
          <textarea name={key} defaultValue={current[key]} maxLength={8000}/></label>)}
        {(Object.keys(lists) as (keyof typeof lists)[]).map(key => <label key={key}>{lists[key]}（1行に1件）
          <textarea name={key} defaultValue={current[key].join("\n")}/></label>)}
      </fieldset>
      {writable && <button disabled={!dirty || saving}>プロジェクトを保存</button>}
      {saved && <p role="status">プロジェクトを保存しました。</p>}
      {error && <p role="alert" className="notice error">{error}</p>}
    </form>
  </details>;
}
