"use client";

import { FirebaseOptions, getApps, initializeApp } from "@firebase/app";
import {
  Auth, GoogleAuthProvider, User, getAuth, linkWithPopup, onAuthStateChanged, signInWithCustomToken, signInWithPopup, signOut,
} from "@firebase/auth";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";

import Link from "next/link";
import { TaskList } from "./task-list";
import { type Credential, request } from "./request";

type Config = { demo: boolean; sheets: boolean; firebase: FirebaseOptions };
type Phase = "pending" | "ready" | "needs_repair";
type Workspace = {
  id: string;
  name: string;
  timezone: string;
  role: "owner" | "admin" | "member" | "viewer";
  provisioning: Phase;
  drive_folder_id: string | null;
  management_sheet_id: string | null;
};
type Operation = { id: string; workspace_id: string; state: Phase; progress: string };
type Profile = { id: string; display_name: string };
type Connection = { connected?: boolean; authorization_url?: string };

const labels: Record<Phase, string> = {
  pending: "初期化待ち",
  ready: "利用可能",
  needs_repair: "確認が必要",
};

function message(error: unknown) {
  return error instanceof Error ? error.message : "操作に失敗しました";
}

export default function Hub({ workspaceId }: { workspaceId?: string }) {
  const [config, setConfig] = useState<Config>();
  const [auth, setAuth] = useState<Auth>();
  const [user, setUser] = useState<User | null>(null);
  const [csrf, setCsrf] = useState("");
  const [demo, setDemo] = useState(false);
  const [profile, setProfile] = useState<Profile>();
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [name, setName] = useState("");
  const [username, setUsername] = useState("");
  const [timezone, setTimezone] = useState("Asia/Tokyo");
  const [busy, setBusy] = useState(false);
  const [initializing, setInitializing] = useState(true);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const draft = useRef<{ key: string; input: string }>(null);
  const loggedIn = demo || !!user || !!csrf;

  useEffect(() => {
    function expire() {
      setCsrf("");
      setWorkspaces([]);
      setProfile(undefined);
      draft.current = null;
      setError("セッションが切れました。もう一度ログインしてください。");
    }
    window.addEventListener("hub-session-expired", expire);
    return () => window.removeEventListener("hub-session-expired", expire);
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.has("storage")) {
      if (params.get("storage") === "connected") setStatus("Google 接続が完了しました。初期化が必要な場合は「初期化を再開」を選んでください。");
      else setError("Google に接続できませんでした。接続をやり直してください。");
      window.history.replaceState(null, "", window.location.pathname);
    }
    let disposed = false;
    let unsubscribe: (() => void) | undefined;
    fetch("/api/config", { cache: "no-store" })
      .then(response => {
        if (!response.ok) throw new Error("接続設定を取得できませんでした");
        return response.json() as Promise<Config>;
      })
      .then(async settings => {
        if (disposed) return;
        setConfig(settings);
        if (settings.demo) {
          setDemo(sessionStorage.getItem("hub-demo") === "true");
          setInitializing(false);
          return;
        }
        if (settings.sheets) {
          const session = await fetch("/api/v1/auth/session", { cache: "no-store" });
          if (session.ok) {
            const result = await session.json();
            if (!disposed) setCsrf(result.data.csrf_token);
          } else if (session.status !== 401) {
            throw new Error("セッションを確認できませんでした");
          }
          if (!disposed) setInitializing(false);
          return;
        }
        if (!settings.firebase.apiKey || !settings.firebase.authDomain || !settings.firebase.projectId) {
          throw new Error("Firebase Web の接続設定が必要です");
        }
        const firebase = getApps()[0] ?? initializeApp(settings.firebase);
        const firebaseAuth = getAuth(firebase);
        setAuth(firebaseAuth);
        unsubscribe = onAuthStateChanged(firebaseAuth, account => {
          setUser(account);
          setInitializing(false);
        });
      })
      .catch(failure => {
        if (disposed) return;
        setError(message(failure));
        setInitializing(false);
      });
    return () => {
      disposed = true;
      unsubscribe?.();
    };
  }, []);

  const token = useCallback(async () => {
    if (csrf) return { csrf };
    if (demo) return "demo-owner";
    if (user) return user.getIdToken();
    throw new Error("ログインしてください");
  }, [demo, user, csrf]);

  const refresh = useCallback(async () => {
    const bearer = await token();
    const [account, entries] = await Promise.all([
      request<Profile>(bearer, "/auth/me"), request<Workspace[]>(bearer, "/workspaces"),
    ]);
    return { account, entries };
  }, [token]);

  useEffect(() => {
    let current = true;
    if (loggedIn) {
      refresh().then(({ account, entries }) => {
        if (current) {
          setProfile(account);
          setWorkspaces(entries);
        }
      }).catch(failure => {
        if (current) setError(message(failure));
      });
    }
    return () => { current = false; };
  }, [loggedIn, refresh]);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    setStatus("");
    try {
      await action();
    } catch (failure) {
      setError(message(failure));
    } finally {
      setBusy(false);
    }
  }

  async function login() {
    await run(async () => {
      if (config?.demo) {
        sessionStorage.setItem("hub-demo", "true");
        setDemo(true);
      } else if (auth) {
        try {
          await signInWithPopup(auth, new GoogleAuthProvider());
        } catch {
          throw new Error("Google ログインに失敗しました。ポップアップとアカウントを確認してください。");
        }
      }
    });
  }

  async function logout() {
    await run(async () => {
      if (demo) {
        sessionStorage.removeItem("hub-demo");
        setDemo(false);
      } else if (csrf) {
        await request({ csrf }, "/auth/logout", { method: "POST" });
        setCsrf("");
      } else if (auth) {
        await signOut(auth);
      }
      setWorkspaces([]);
      setProfile(undefined);
      draft.current = null;
    });
  }

  async function linkGoogleLogin() {
    if (!user) return;
    await run(async () => {
      try {
        await linkWithPopup(user, new GoogleAuthProvider());
      } catch {
        throw new Error("Googleログインを連携できませんでした。ポップアップとアカウントを確認してください。");
      }
      setStatus("このアカウントでGoogleログインを利用できます。");
    });
  }

  async function loginWithPassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!auth && !config?.sheets) return;
    const form = event.currentTarget;
    const password = new FormData(form).get("password");
    await run(async () => {
      const response = await fetch("/api/v1/auth/password", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
      const result = await response.json();
      if (!response.ok) {
        throw new Error(result.error?.message ?? "ログインできませんでした");
      }
      if (config?.sheets && typeof result.data?.csrf_token === "string") {
        setCsrf(result.data.csrf_token);
      } else if (auth && typeof result.custom_token === "string") {
        try {
          await signInWithCustomToken(auth, result.custom_token);
        } catch {
          throw new Error("ログインできませんでした。アカウントの設定をご確認ください。");
        }
      } else {
        throw new Error("ログイン設定を確認してください。");
      }
      form.reset();
      setUsername("");
    });
  }

  async function resetPassword() {
    await run(async () => {
      const response = await fetch("/api/v1/auth/password-reset", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username }),
      });
      if (!response.ok) {
        const result = await response.json().catch(() => null);
        throw new Error(result?.error?.message ?? "再設定を受け付けられませんでした");
      }
      setStatus("登録済みのアカウントには、パスワード再設定の案内が届きます。");
    });
  }

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await run(async () => {
      const input = JSON.stringify({ name, timezone });
      if (draft.current?.input !== input) draft.current = { key: crypto.randomUUID(), input };
      await request<Operation>(await token(), "/workspaces", {
        method: "POST",
        body: input,
        headers: { "Idempotency-Key": draft.current.key },
      });
      const { entries } = await refresh();
      setWorkspaces(entries);
      draft.current = null;
      setName("");
      setStatus("ワークスペースを作成しました。Google 接続へ進んでください。");
    });
  }

  async function resume(workspace: Workspace, bearer: Credential) {
    const path = `/workspaces/${workspace.id}`;
    const operation = await request<Operation>(bearer, `${path}/initialization`);
    const result = await request<Operation>(bearer, `${path}/operations/${operation.id}/resume`, {
      method: "POST",
    });
    setWorkspaces((await refresh()).entries);
    if (result.state === "ready") setStatus("ワークスペースの初期化が完了しました。");
    else if (result.state === "needs_repair") {
      setError("保存結果を確認できませんでした。再開すると作成済みのリソースを照合します。");
    } else {
      setStatus("初期化の前に Google を接続してください。");
    }
  }

  async function connect(workspace: Workspace) {
    await run(async () => {
      const bearer = await token();
      const connection = await request<Connection>(
        bearer, `/workspaces/${workspace.id}/storage/oauth/start`, { method: "POST" },
      );
      if (connection.authorization_url) {
        window.location.assign(connection.authorization_url);
      } else if (connection.connected) {
        await resume(workspace, bearer);
      }
    });
  }

  const selected = workspaces.find(workspace => workspace.id === workspaceId);
  return (
    <>
      <header className="bar">
        <div className="bar-inner">
          <span className="brand"><span className="brand-icon" aria-hidden="true">H</span>AI Project Hub</span>
          {loggedIn && <div className="account">
            {profile?.display_name}
            {profile && user && !user.providerData.some(provider => provider.providerId === "google.com") &&
              <button className="secondary" disabled={busy} onClick={linkGoogleLogin}>Googleログインを連携</button>}
            <button className="secondary" disabled={busy} onClick={logout}>ログアウト</button>
          </div>}
        </div>
      </header>
      <main>
        {status && <p className="notice" role="status">{status}</p>}
        {error && <p className="notice error" role="alert">{error}</p>}
        {initializing && <p role="status">読み込み中…</p>}
        {!initializing && !loggedIn && <section className="panel login">
          <h1>ワークスペースにログイン</h1>
          <p>プロジェクトの保存先を設定し、ワークスペースを管理できます。</p>
          {(config?.demo || auth) && <button disabled={busy} onClick={login}>
            {config?.demo ? "デモを開く" : "Google でログイン"}
          </button>}
          {!config?.demo && (config?.sheets || auth) && <form className="password-login" onSubmit={loginWithPassword}>
            <label>ユーザー名
              <input required autoComplete="username" minLength={3} maxLength={32}
                value={username} onChange={event => setUsername(event.target.value)} />
            </label>
            <label>パスワード
              <input required name="password" type="password" autoComplete="current-password" maxLength={4096} />
            </label>
            <div className="actions">
              <button disabled={busy}>ログイン</button>
              {config?.sheets ? <small>パスワードの再設定は管理者にご依頼ください。</small> :
              <button type="button" className="secondary" disabled={busy || username.trim().length < 3}
                onClick={resetPassword}>パスワードを再設定</button>}
            </div>
          </form>}
        </section>}
        {loggedIn && profile && workspaceId && <>
          <Link href="/">← ワークスペース一覧</Link>
          {selected?.provisioning === "ready" ?
            <TaskList key={selected.id + profile.id} workspace={selected} userId={profile.id} token={token} /> :
            <p role="status">このワークスペースのタスクを表示できません。所属と初期化状態を確認してください。</p>}
        </>}
        {loggedIn && profile && !workspaceId && <>
          <h1>ワークスペース</h1>
          <div className="workspace-layout">
            <section aria-label="ワークスペース一覧">
              {workspaces.length === 0 && <p className="panel empty">ワークスペースはまだありません。</p>}
              <ul className="workspaces">
                {workspaces.map(workspace => <li className="panel workspace" key={workspace.id}>
                  <div className="workspace-title">
                    <h2>{workspace.name}</h2>
                    <span className={`phase ${workspace.provisioning}`}>{labels[workspace.provisioning]}</span>
                  </div>
                  <p>{workspace.role} · {workspace.timezone}</p>
                  {workspace.provisioning === "ready" && <p className="actions">
                    <Link href={`/w/${workspace.id}?view=dashboard`}>ダッシュボードを開く</Link>
                    <Link href={`/w/${workspace.id}`}>タスク一覧を開く</Link>
                  </p>}
                  {workspace.provisioning === "ready" && !config?.demo && <div className="actions">
                    {workspace.role === "owner" && <button className="secondary" disabled={busy}
                      onClick={() => connect(workspace)}>Google を再接続</button>}
                    {workspace.management_sheet_id && <a href={`https://docs.google.com/spreadsheets/d/${encodeURIComponent(workspace.management_sheet_id)}/edit`}>Management を開く</a>}
                    {workspace.drive_folder_id && <a href={`https://drive.google.com/drive/folders/${encodeURIComponent(workspace.drive_folder_id)}`}>Drive を開く</a>}
                  </div>}
                  {workspace.role === "owner" && workspace.provisioning !== "ready" && <div className="actions">
                    <button disabled={busy} onClick={() => connect(workspace)}>Google を接続</button>
                    <button className="secondary" disabled={busy} onClick={() => run(async () => resume(workspace, await token()))}>初期化を再開</button>
                  </div>}
                </li>)}
              </ul>
            </section>
            <form className="panel create" onSubmit={create}>
              <h2>ワークスペースを作成</h2>
              <label>名前<input required maxLength={120} value={name} onChange={event => setName(event.target.value)} /></label>
              <label>タイムゾーン<input required maxLength={120} value={timezone} onChange={event => setTimezone(event.target.value)} /></label>
              <button disabled={busy || !name.trim()}>作成</button>
            </form>
          </div>
        </>}
      </main>
    </>
  );
}
