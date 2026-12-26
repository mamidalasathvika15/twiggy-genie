import { useEffect, useState } from "react";
import { api, Cart, Line, Order, rupees } from "./api";

/** India's own food marks: green dot for vegetarian, brown triangle for non-vegetarian. */
export function VegMark({ type }: { type: string }) {
  const label = { veg: "Vegetarian", egg: "Contains egg", nonveg: "Non-vegetarian" }[type] ?? type;
  return (
    <svg className={`mark ${type}`} viewBox="0 0 16 16" role="img" aria-label={label}>
      <rect x="1" y="1" width="14" height="14" rx="2" />
      {type === "nonveg" ? <path d="M8 4l4.2 7.5H3.8z" /> : <circle cx="8" cy="8" r="3.6" />}
    </svg>
  );
}

export function Lines({ items, onChange }: { items: Line[]; onChange?: (id: string, quantity: number) => void }) {
  return (
    <ul className="lines">
      {items.map((i) => (
        <li key={i.dish_id}>
          <VegMark type={i.veg_type} />
          <span className="dish">{i.name}</span>
          {onChange ? (
            <span className="stepper">
              <button aria-label={`One less ${i.name}`} onClick={() => onChange(i.dish_id, i.quantity - 1)}>−</button>
              <span>{i.quantity}</span>
              <button aria-label={`One more ${i.name}`} disabled={i.quantity >= 20} onClick={() => onChange(i.dish_id, i.quantity + 1)}>+</button>
            </span>
          ) : <span className="qty">× {i.quantity}</span>}
          <span className="amount">{rupees(i.line_total)}</span>
        </li>
      ))}
    </ul>
  );
}

export function Bill({ cart, setCart, busy, onCheckout }: { cart: Cart; setCart: (c: Cart) => void; busy: boolean; onCheckout: () => void }) {
  const [error, setError] = useState("");
  const change = async (id: string, quantity: number) => {
    setError("");
    try {
      setCart(await api("PUT", `/cart/items/${id}`, { quantity }));
    } catch (e) {
      setError((e as Error).message);
    }
  };
  return (
    <div className="bill">
      <h2>{cart.items.length ? cart.restaurant_name : "Your cart"}</h2>
      {cart.items.length === 0 ? (
        <p className="muted">Empty for now. Ask Genie for a dish and it shows up here.</p>
      ) : (
        <>
          <p className="muted">Arrives in about {cart.eta_minutes} minutes</p>
          <Lines items={cart.items} onChange={busy ? undefined : change} />
          <p className="total"><span>Total</span><span>{rupees(cart.total)}</span></p>
          {cart.warnings.map((w) => <p key={w} className="caution">{w}</p>)}
          {error && <p className="error" role="alert">{error}</p>}
          <button className="primary" disabled={busy} onClick={onCheckout}>Review order</button>
        </>
      )}
    </div>
  );
}

const STEPS = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];
const STEP_TEXT: Record<string, string> = {
  PLACED: "Order placed", ACCEPTED: "Restaurant accepted", PREPARING: "Being cooked", OUT_FOR_DELIVERY: "On the way", DELIVERED: "Delivered", CANCELLED: "Cancelled",
};

/** Follows the order over server-sent events until it is delivered or cancelled. */
export function LiveOrder({ initial, onUpdate }: { initial: Order; onUpdate?: (text: string) => void }) {
  const [order, setOrder] = useState(initial);
  const [error, setError] = useState("");
  const live = order.status !== "DELIVERED" && order.status !== "CANCELLED";
  useEffect(() => {
    if (!live) return;
    const source = new EventSource(`/api/orders/${initial.order_id}/events`);
    let last = "";
    source.onmessage = (e) => {
      const next: Order = JSON.parse(e.data);
      setOrder(next);
      if (last && last !== next.status) onUpdate?.(`${STEP_TEXT[next.status]}: ${next.restaurant_name}`);
      last = next.status;
      if (next.status === "DELIVERED" || next.status === "CANCELLED") source.close();
    };
    return () => source.close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initial.order_id, live]);

  const cancel = async () => {
    try {
      setOrder(await api("POST", `/orders/${order.order_id}/cancel`));
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const at = STEPS.indexOf(order.status);
  return (
    <div className="ticket">
      <p className="ticket-head"><strong>{order.restaurant_name}</strong><span>{order.order_id}</span></p>
      <Lines items={order.items} />
      <p className="total"><span>Total</span><span>{rupees(order.total)}</span></p>
      <p className="status" role="status">{STEP_TEXT[order.status]}{live && `, about ${order.eta_minutes} minutes from ordering`}</p>
      {order.status !== "CANCELLED" && (
        <ol className="steps" aria-hidden="true">{STEPS.map((s, i) => <li key={s} className={i < at || !live ? "done" : i === at ? "now" : ""} />)}</ol>
      )}
      {error && <p className="error" role="alert">{error}</p>}
      {order.can_cancel && <button className="link" onClick={cancel}>Cancel order</button>}
    </div>
  );
}
