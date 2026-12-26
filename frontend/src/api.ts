export type Profile = {
  email: string; name: string; address: string; city: string; diet: string; allergens: string[]; default_budget: number | null;
};
export type Line = {
  dish_id: string; name: string; quantity: number; unit_price: number; line_total: number; veg_type: string; spice_level: number;
};
export type Cart = {
  restaurant_name?: string | null; items: Line[]; total: number; eta_minutes?: number | null; warnings: string[];
};
export type Preview = {
  cart: Cart; total: number; eta_minutes: number; delivery_address: string;
  requires_second_confirmation: boolean; second_confirmation_reasons: string[];
};
export type Order = {
  order_id: string; status: string; restaurant_name: string; items: Line[]; total: number; eta_minutes: number;
  delivery_address: string; placed_at: string; can_cancel: boolean; timeline: { status: string; at: string }[];
};
export type Tool = { id: number; name: string; args: Record<string, unknown>; ok?: boolean; summary?: string; ms?: number };
export type Message = {
  role: "user" | "assistant"; text: string; trace?: Tool[]; preview?: Preview | null; order?: Order | null; notice?: string;
};
export type ChatEvent =
  | { type: "text"; delta: string }
  | ({ type: "tool_start" | "tool_end" } & Tool)
  | { type: "cart"; cart: Cart }
  | { type: "preview"; preview: Preview }
  | { type: "reconfirm"; total: number; reasons: string[] }
  | { type: "order"; order: Order }
  | { type: "notice" | "error"; text: string }
  | { type: "done"; text: string; trace: Tool[]; awaiting_yes: boolean };

export class ApiError extends Error {
  constructor(message: string, public status: number) {
    super(message);
  }
}

async function failure(res: Response): Promise<ApiError> {
  const body = await res.json().catch(() => null);
  const message = body?.error?.message ?? (res.status === 422 ? "Check the highlighted details and try again." : "Twiggy can't be reached. Try again in a moment.");
  return new ApiError(message, res.status);
}

export async function api<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api${path}`, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw await failure(res);
  return res.status === 204 ? (undefined as T) : res.json();
}

/** Send one chat message and hand over each server-sent event as it arrives. */
export async function streamChat(message: string, onEvent: (e: ChatEvent) => void): Promise<void> {
  const res = await fetch("/api/chat", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message }),
  });
  if (!res.ok || !res.body) throw await failure(res);
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const parts = buffer.split("\n\n");
    buffer = parts.pop()!;
    for (const part of parts) if (part.startsWith("data: ")) onEvent(JSON.parse(part.slice(6)));
  }
}

export const rupees = (n: number) => `₹${n.toLocaleString("en-IN")}`;
