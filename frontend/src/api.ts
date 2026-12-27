const base = import.meta.env.VITE_API_URL || "http://127.0.0.1:8000";
export const mcpUrl = "https://twiggy-genie-api-staging.vercel.app/mcp";
export const mcpUsesCurrentSession =
  base.replace(/\/+$/, "") === new URL(mcpUrl).origin;
export const auth = () => sessionStorage.getItem("token") || "";
export async function api(
  path: string,
  body?: unknown,
  method = body ? "POST" : "GET",
) {
  const r = await fetch(
    base + (path === "health" ? "/health" : "/api/" + path),
    {
      method,
      headers: {
        "Content-Type": "application/json",
        ...(auth() ? { Authorization: "Bearer " + auth() } : {}),
      },
      body: JSON.stringify(body),
    },
  );
  if (!r.ok) {
    const error = (await r.json()).detail;
    if (r.status === 401 && auth()) {
      sessionStorage.clear();
      location.reload();
    }
    throw Error(
      typeof error === "string"
        ? error
        : error?.[0]?.msg || "Check your details",
    );
  }
  return path === "chat" ? r : await r.json();
}
export type ChatAction =
  | { kind: "search"; query: string; mode: "search" | "restaurants" }
  | { kind: "add_item"; dish_id: string }
  | { kind: "preview_cart" }
  | {
      kind: "replace_cart" | "keep_cart" | "place_order";
      cart_version: number;
    };

export async function stream(
  turn: { text: string } | { action: ChatAction },
  context: string,
  onEvent: (type: string, data: any) => void,
) {
  const r: Response = await api("chat", { ...turn, context });
  const reader = r.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += value;
    const lines = buf.split("\n");
    buf = lines.pop()!;
    for (const line of lines)
      if (line.startsWith("data: ")) {
        const { type, data } = JSON.parse(line.slice(6));
        onEvent(type, data);
      }
  }
}
export type Profile = {
  address: string | null;
  city: string;
  diet: string;
  allergens: string[];
  lat?: number | null;
  lng?: number | null;
};
export type Item = {
  id: string;
  name: string;
  restaurant: string;
  restaurant_id: string;
  price: number;
  quantity: number;
  rating: number;
  eta_minutes: number;
  veg_type: string;
  allergens: string[];
  spice_level: number;
};
export type Cart = {
  items: Item[];
  version: number;
  total: number;
  eta_minutes: number;
};
export type Order = Cart & {
  order_id: string;
  status: string;
  cancellable: boolean;
};
export const money = (n: number) => "₹" + n.toLocaleString("en-IN");
