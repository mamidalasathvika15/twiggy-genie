import { FormEvent, ReactNode, useEffect, useRef, useState } from "react";
import { ProfileFields } from "./Account";
import { api, Order, Profile } from "./api";
import { LiveOrder } from "./Bill";

export function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { ref.current?.showModal(); }, []);
  return (
    <dialog ref={ref} onClose={onClose} onClick={(e) => e.target === ref.current && ref.current.close()}>
      <div className="dialog-body">
        <header><h2>{title}</h2><button className="link" onClick={() => ref.current?.close()}>Close</button></header>
        {children}
      </div>
    </dialog>
  );
}

export function OrdersDialog({ onClose }: { onClose: () => void }) {
  const [orders, setOrders] = useState<Order[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => { api<Order[]>("GET", "/orders").then(setOrders, (e) => setError(e.message)); }, []);
  return (
    <Dialog title="Your orders" onClose={onClose}>
      {error && <p className="error" role="alert">{error}</p>}
      {orders?.length === 0 && <p className="muted">No orders yet. Your first one will be listed here.</p>}
      {orders?.map((o) => <LiveOrder key={o.order_id} initial={o} />)}
    </Dialog>
  );
}

export function ProfileDialog({ profile, onSaved, onClose }: { profile: Profile; onSaved: (p: Profile) => void; onClose: () => void }) {
  const [draft, setDraft] = useState<Omit<Profile, "email">>(profile);
  const [error, setError] = useState("");
  const save = async (e: FormEvent) => {
    e.preventDefault();
    try {
      onSaved(await api("PUT", "/me", draft));
      onClose();
    } catch (err) {
      setError((err as Error).message);
    }
  };
  return (
    <Dialog title="Your profile" onClose={onClose}>
      <form onSubmit={save}>
        <ProfileFields value={draft} onChange={setDraft} />
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary">Save profile</button>
      </form>
    </Dialog>
  );
}

export function ConnectDialog({ onClose }: { onClose: () => void }) {
  const [token, setToken] = useState("");
  const [error, setError] = useState("");
  const url = `${location.origin}/mcp`;
  const config = JSON.stringify({ mcpServers: { twiggy: { command: "npx", args: ["-y", "mcp-remote", url, "--header", "Authorization:${AUTH_HEADER}"], env: { AUTH_HEADER: `Bearer ${token || "YOUR_TOKEN"}` } } } }, null, 2);
  const create = () => api<{ token: string }>("POST", "/mcp-token").then((r) => setToken(r.token), (e) => setError(e.message));
  return (
    <Dialog title="Use Twiggy in another assistant" onClose={onClose}>
      <p>Order from Claude Desktop, Cursor or MCP Inspector with the same cart, profile and safety rules.</p>
      <p><strong>Server address</strong><br /><code>{url}</code></p>
      {token ? (
        <>
          <p><strong>Your token.</strong> Copy it now, because it is shown only once. Anyone who has it can order as you.</p>
          <pre>{token}</pre>
          <p><strong>Claude Desktop settings</strong></p>
          <pre>{config}</pre>
          <button className="primary" onClick={() => navigator.clipboard.writeText(config)}>Copy settings</button>
        </>
      ) : (
        <>
          <p className="muted">A new token replaces your old one and works for 30 days.</p>
          <button className="primary" onClick={create}>Create token</button>
        </>
      )}
      {error && <p className="error" role="alert">{error}</p>}
    </Dialog>
  );
}
