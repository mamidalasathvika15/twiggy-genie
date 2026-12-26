import "@fontsource/baloo-2/600.css";
import "@fontsource/mukta/400.css";
import "@fontsource/mukta/600.css";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { Welcome } from "./Account";
import { api, ApiError, Cart, Message, Profile, rupees, streamChat, Tool } from "./api";
import { Bill, Lines, LiveOrder } from "./Bill";
import { ConnectDialog, OrdersDialog, ProfileDialog } from "./Dialogs";
import "./styles.css";
import { useVoice } from "./voice";

const NO_CART: Cart = { items: [], total: 0, warnings: [] };
const TOOL_TEXT: Record<string, string> = {
  search_restaurants: "Searched restaurants", get_menu: "Read the menu", add_to_cart: "Added to cart", update_cart_item: "Changed the cart",
  view_cart: "Checked the cart", preview_order: "Prepared the bill", place_order: "Placed the order", track_order: "Checked the order",
  cancel_order: "Cancelled the order", get_usual_orders: "Looked up your usuals",
};

function Trace({ tools, live }: { tools: Tool[]; live: boolean }) {
  if (!tools.length) return null;
  return (
    <details className="trace" open={live || undefined}>
      <summary>{tools.length === 1 ? "1 step" : `${tools.length} steps`}</summary>
      <ol>
        {tools.map((t) => (
          <li key={t.id} className={t.ok === false ? "bad" : ""}>
            <span>{TOOL_TEXT[t.name] ?? t.name}</span>
            <span className="muted">{t.summary ?? "Working"}{t.ms !== undefined && ` (${t.ms} ms)`}</span>
            <code>{t.name}({Object.entries(t.args).filter(([k]) => k !== "confirmation_id").map(([k, v]) => `${k}: ${JSON.stringify(v)}`).join(", ")})</code>
          </li>
        ))}
      </ol>
    </details>
  );
}

function Home({ profile, setProfile, onSignOut }: { profile: Profile; setProfile: (p: Profile) => void; onSignOut: () => void }) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [ideas, setIdeas] = useState<string[]>([]);
  const [cart, setCart] = useState<Cart>(NO_CART);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [awaitingYes, setAwaitingYes] = useState(false);
  const [dialog, setDialog] = useState<"orders" | "profile" | "connect" | null>(null);
  const [billOpen, setBillOpen] = useState(false);
  const [ready, setReady] = useState(false);
  const end = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);

  const refreshCart = useCallback(() => api<Cart>("GET", "/cart").then(setCart), []);
  useEffect(() => {
    api<{ messages: Message[]; ideas: string[] }>("GET", "/chat").then((c) => {
      setMessages(c.messages);
      setIdeas(c.ideas);
      setReady(true);
    });
    refreshCart();
  }, [refreshCart]);
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [messages]);

  const patchLast = (fn: (m: Message) => Message) => setMessages((all) => [...all.slice(0, -1), fn(all[all.length - 1])]);

  const send = async (text: string) => {
    text = text.trim();
    if (!text || busy) return;
    setDraft("");
    setBusy(true);
    setAwaitingYes(false);
    setBillOpen(false);
    setMessages((all) => [...all, { role: "user", text }, { role: "assistant", text: "", trace: [] }]);
    try {
      let finished = false;
      await streamChat(text, (e) => {
        if (e.type === "text") patchLast((m) => ({ ...m, text: m.text + e.delta }));
        else if (e.type === "tool_start") patchLast((m) => ({ ...m, trace: [...(m.trace ?? []), e] }));
        else if (e.type === "tool_end") patchLast((m) => ({ ...m, trace: m.trace?.map((t) => (t.id === e.id ? e : t)) }));
        else if (e.type === "cart") setCart(e.cart);
        else if (e.type === "preview") patchLast((m) => ({ ...m, preview: e.preview }));
        else if (e.type === "order") patchLast((m) => ({ ...m, order: e.order }));
        else if (e.type === "notice") patchLast((m) => ({ ...m, notice: e.text }));
        else if (e.type === "error") { finished = true; patchLast((m) => ({ ...m, text: e.text })); }
        else if (e.type === "done") {
          finished = true;
          setAwaitingYes(e.awaiting_yes);
          if (voice.speakReplies || spoken.current) voice.speak(e.text);
        }
      });
      if (!finished) patchLast((m) => ({ ...m, text: m.text || "The connection dropped. Check your cart, then try again." }));
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return onSignOut();
      patchLast((m) => ({ ...m, text: err instanceof ApiError ? err.message : "The connection dropped. Check your cart, then try again." }));
    } finally {
      spoken.current = false;
      setBusy(false);
      refreshCart().catch(() => {});
      input.current?.focus();
    }
  };
  const spoken = useRef(false);
  const voice = useVoice(setDraft, (text) => { spoken.current = true; send(text); });

  const newChat = async () => {
    await api("DELETE", "/chat");
    setMessages([]);
    setAwaitingYes(false);
  };
  const signOut = async () => { await api("POST", "/auth/logout").catch(() => {}); onSignOut(); };
  const submit = (e: FormEvent) => { e.preventDefault(); send(draft); };
  const count = cart.items.reduce((n, i) => n + i.quantity, 0);

  return (
    <div className="app">
      <header className="top">
        <p className="brand">Genie <span>by Twiggy</span></p>
        <nav>
          <button className="link" onClick={newChat} disabled={busy || !messages.length}>New chat</button>
          <button className="link" onClick={() => setDialog("orders")}>Orders</button>
          <button className="link" onClick={() => setDialog("connect")}>Connect</button>
          <button className="link" onClick={() => setDialog("profile")}>Profile</button>
          <button className="link" onClick={signOut}>Log out</button>
        </nav>
      </header>

      <main className="chat">
        <div className="scroll">
          {ready && messages.length === 0 && (
            <div className="start">
              <h1>{profile.name ? `What are you hungry for, ${profile.name}?` : "What are you hungry for?"}</h1>
              <p className="muted">Type it, or tap the mic and say it. English and Hinglish both work.</p>
              <div className="ideas">{ideas.map((i) => <button key={i} onClick={() => send(i)}>{i}</button>)}</div>
            </div>
          )}
          <div aria-live="polite">
            {messages.map((m, n) => {
              const last = n === messages.length - 1;
              if (m.role === "user") return <p key={n} className="bubble user">{m.text}</p>;
              return (
                <div key={n} className="reply">
                  <Trace tools={m.trace ?? []} live={busy && last} />
                  {m.notice && <p className="caution">{m.notice}</p>}
                  {m.text ? <p className="bubble">{m.text}</p> : busy && last && !m.trace?.length && <p className="bubble thinking">Thinking</p>}
                  {m.preview && !m.order && (
                    <div className="ticket">
                      <p className="ticket-head"><strong>{m.preview.cart.restaurant_name}</strong><span>{m.preview.eta_minutes} minutes</span></p>
                      <Lines items={m.preview.cart.items} />
                      <p className="total"><span>Total</span><span>{rupees(m.preview.total)}</span></p>
                      <p className="muted">To {m.preview.delivery_address}</p>
                    </div>
                  )}
                  {m.order && <LiveOrder initial={m.order} onUpdate={(t) => voice.speakReplies && voice.speak(t)} />}
                  {last && awaitingYes && !busy && (
                    <div className="confirm">
                      <button className="primary" onClick={() => send("Yes, place it")}>Yes, place it</button>
                      <button onClick={() => send("Not yet")}>Not yet</button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
          <div ref={end} />
        </div>

        <form className="composer" onSubmit={submit}>
          {voice.problem && <p className="error" role="alert">{voice.problem}</p>}
          <input ref={input} value={draft} onChange={(e) => setDraft(e.target.value)} maxLength={1000} aria-label="Message Genie"
            placeholder={voice.listening ? "Listening" : "Something spicy under ₹300"} autoFocus />
          {voice.canListen && (
            <button type="button" className={voice.listening ? "mic on" : "mic"} onClick={voice.toggleListening} disabled={busy} aria-pressed={voice.listening} aria-label={voice.listening ? "Stop listening" : "Speak your order"}>
              <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5.5 11.5a6.5 6.5 0 0013 0M12 18v3" /></svg>
            </button>
          )}
          <button className="primary" disabled={busy || !draft.trim()}>Send</button>
          <label className="speak"><input type="checkbox" checked={voice.speakReplies} onChange={(e) => voice.setSpeakReplies(e.target.checked)} />Read replies aloud</label>
        </form>
      </main>

      <aside className={billOpen ? "side open" : "side"}>
        <button className="bill-toggle" aria-expanded={billOpen} onClick={() => setBillOpen(!billOpen)}>
          <span>{count ? `${count} in cart` : "Cart is empty"}</span><span>{count ? rupees(cart.total) : ""}</span>
        </button>
        <Bill cart={cart} setCart={(c) => { setCart(c); setAwaitingYes(false); }} busy={busy} onCheckout={() => send("Place the order")} />
      </aside>

      {dialog === "orders" && <OrdersDialog onClose={() => setDialog(null)} />}
      {dialog === "connect" && <ConnectDialog onClose={() => setDialog(null)} />}
      {dialog === "profile" && <ProfileDialog profile={profile} onSaved={(p) => { setProfile(p); refreshCart(); }} onClose={() => setDialog(null)} />}
    </div>
  );
}

function App() {
  const [profile, setProfile] = useState<Profile | null | undefined>(undefined);
  useEffect(() => { api<Profile>("GET", "/me").then(setProfile, () => setProfile(null)); }, []);
  if (profile === undefined) return null;
  return profile ? <Home key={profile.email} profile={profile} setProfile={setProfile} onSignOut={() => setProfile(null)} /> : <Welcome onSignedIn={setProfile} />;
}

createRoot(document.getElementById("root")!).render(<App />);
