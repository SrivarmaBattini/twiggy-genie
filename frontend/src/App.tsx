import { useState, useEffect, useRef } from "react";
import {
  ArrowUpRight,
  ArrowUp,
  MapPin,
  ShoppingBag,
  ChevronDown,
  UserRound,
  Store,
  Leaf,
  Flame,
  Timer,
  Plus,
  Minus,
  Check,
  X,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import Account from "./Profile";
import McpSetup from "./McpSetup";
import {
  api,
  auth,
  money,
  stream,
  type Cart,
  type Item,
  type Order,
  type Profile,
} from "./api";
import { Bag, Genie } from "./Art";
const prompts = [
  [
    Flame,
    "Something spicy",
    "Under ₹300",
    "Find something spicy under ₹300",
    "orange",
  ],
  [
    Leaf,
    "Veg picks",
    "Top-rated dishes",
    "Find top rated vegetarian dishes",
    "green",
  ],
  [
    Timer,
    "Quick delivery",
    "Within 30 minutes",
    "Find food within 30 minutes",
    "blue",
  ],
  [
    Store,
    "Restaurants nearby",
    "Explore menus",
    "Show restaurants near me",
    "purple",
  ],
] as const;
const initial = {
  city: "Bengaluru",
  address: null,
  diet: "nonveg",
  allergens: [],
};
type Message = {
  user?: string;
  text?: string;
  error?: string;
  trace?: { name: string; ok?: boolean; total?: number; matches?: number }[];
  dishes?: Item[];
  restaurants?: { id: string; name: string; cuisine: string; rating: number }[];
  confirmation_required?: Cart & { again?: boolean; delivery_address?: string };
  order?: Order;
};
function Summary({ cart }: { cart: Cart }) {
  return (
    <>
      <strong>{cart.items[0]?.restaurant}</strong>
      {cart.items.map((i) => (
        <div key={i.id} className="between">
          <span>
            {i.quantity} × {i.name}
          </span>
          {money(i.price * i.quantity)}
        </div>
      ))}
      <div className="between">
        <b>{money(cart.total)}</b>
        <span>{cart.eta_minutes} min</span>
      </div>
    </>
  );
}
export default function App() {
  const [session, setSession] = useState<{ email: string; profile: Profile }>(),
    [checking, setChecking] = useState(() => !!auth()),
    [sessionError, setSessionError] = useState(""),
    [mode, setMode] = useState("Sign in");
  useEffect(() => {
    if (!auth()) return;
    api("session")
      .then(setSession)
      .catch(() =>
        setSessionError("Unable to check your session. Reload to try again."),
      )
      .finally(() => setChecking(false));
  }, []);
  if (session)
    return <OrderingApp profile={session.profile} email={session.email} />;
  return (
    <>
      <header>
        <nav>
          <div className="brand">
            <img src="/favicon.svg" width="41" alt="" />
            Twiggy <em>Genie</em>
          </div>
          <div className="grow" />
          <McpSetup signedIn={false} />
        </nav>
      </header>
      <main className="auth-main">
        <section className="auth-intro">
          <Genie />
          <h1>
            Your next meal starts <em>here.</em>
          </h1>
          <p>
            Sign in to chat with Genie, save your preferences, and track your
            orders.
          </p>
        </section>
        {checking ? (
          <p role="status">Checking your session…</p>
        ) : sessionError ? (
          <div className="auth-form">
            <div className="account">
              <p role="alert">{sessionError}</p>
              <button className="primary" onClick={() => location.reload()}>
                Reload
              </button>
            </div>
          </div>
        ) : (
          <Account mode={mode} set={setMode} profile={initial} />
        )}
      </main>
    </>
  );
}

function OrderingApp({
  profile: initialProfile,
  email,
}: {
  profile: Profile;
  email: string;
}) {
  const [profile, setProfile] = useState(initialProfile),
    [mode, setMode] = useState(""),
    [open, toggle] = useState(false),
    [cart, setCart] = useState<Cart>({
      items: [],
      version: 0,
      total: 0,
      eta_minutes: 0,
    }),
    [orders, setOrders] = useState<Order[]>([]),
    [messages, show] = useState<Message[]>([]),
    [input, type] = useState(""),
    [busy, loading] = useState(false),
    [error, fail] = useState(""),
    [local, offline] = useState(false);
  const context = useRef(""),
    end = useRef<HTMLDivElement>(null);
  async function refresh() {
    const [c, o] = await Promise.all([api("view_cart", {}), api("orders")]);
    setCart(c);
    setOrders(o);
  }
  useEffect(() => {
    (async () => {
      try {
        offline(!(await api("health")).ai);
        await refresh();
      } catch {
        fail("Unable to connect to Twiggy. Check the backend and reload.");
      }
    })();
  }, []);
  useEffect(() => {
    if (!busy && auth()) {
      const t = setInterval(
        () => refresh().catch(() => fail("Unable to refresh order details.")),
        7000,
      );
      return () => clearInterval(t);
    }
  }, [busy, profile]);
  useEffect(() => {
    const last = messages.at(-1);
    if (last?.dishes || last?.restaurants) {
      end.current?.previousElementSibling?.scrollIntoView({ block: "start" });
    } else end.current?.scrollIntoView({ block: "nearest" });
  }, [messages]);
  const preview = messages.at(-1)?.confirmation_required;
  const pending = preview && preview.version === cart.version;
  async function send(text: string) {
    if (!text.trim() || busy) return;
    toggle(false);
    loading(true);
    type("");
    fail("");
    const msg: Message = { text: "", trace: [] };
    const next = [...messages, { user: text }];
    show([...next, msg]);
    try {
      await stream(text, context.current, (kind, d) => {
        if (kind === "done") context.current = d.context;
        if (kind === "message_delta") msg.text += d;
        if (kind === "tool_start") msg.trace!.push({ name: d });
        if (kind === "tool_result") msg.trace![msg.trace!.length - 1] = d;
        if (kind === "cart_update") setCart(d);
        if (kind === "delivery_address")
          setProfile((current) => ({ ...current, address: d }));
        if (
          [
            "dishes",
            "restaurants",
            "confirmation_required",
            "error",
            "order",
          ].includes(kind)
        )
          Object.assign(msg, { [kind]: d });
        if (kind === "order_placed") msg.order = d;
        show([...next, { ...msg }]);
      });
      await refresh();
    } catch (e) {
      fail((e as Error).message);
    } finally {
      loading(false);
    }
  }
  async function edit(i: Item, n: number) {
    loading(true);
    fail("");
    try {
      setCart(
        await api("add_to_cart", {
          operation: n ? "update" : "remove",
          quantity: n || 1,
          dish_id: i.id,
        }),
      );
      context.current = "";
      show([
        ...messages,
        { text: "Cart updated. Preview it to confirm the new total." },
      ]);
    } catch (e) {
      fail((e as Error).message);
    } finally {
      loading(false);
    }
  }
  const count = cart.items.reduce((a, i) => a + i.quantity, 0);
  const approve = () =>
    send(preview?.again ? "Confirm again" : "Yes, place it");
  return (
    <>
      <header>
        <nav>
          <div className="brand">
            <img src="/favicon.svg" width="41" alt="" />
            Twiggy <em>Genie</em>
          </div>
          <button className="city" onClick={() => setMode("Profile")}>
            <MapPin size={17} />
            {profile.city}
            <ChevronDown size={15} />
          </button>
          <div className="grow" />
          <McpSetup signedIn />
          <button className="accountBtn" onClick={() => setMode("Profile")}>
            <UserRound size={18} />
            Profile
          </button>
          <button
            className="mobile"
            aria-label="Open cart"
            onClick={() => toggle(true)}
          >
            <ShoppingBag size={21} />
            {count}
          </button>
        </nav>
      </header>
      <main>
        <section className="chat panel">
          <div className="bar">
            <span className="tint">
              <Sparkles size={19} />
            </span>
            <h2>Genie Chat</h2>
            <span className="status">
              <i />
              {error.includes("connect")
                ? "Offline"
                : local
                  ? "Local mode"
                  : "Online"}
            </span>
            <button className="profile" onClick={() => setMode("Profile")}>
              Preferences
              <ChevronDown size={14} />
            </button>
          </div>
          <div className={"history " + (!messages.length ? "welcome" : "")}>
            {!messages.length ? (
              <div className="intro">
                <Genie />
                <h1>
                  What are you <em>craving?</em>
                </h1>
                <p>Tell me your taste, budget, or dietary needs.</p>
                <div className="suggestions">
                  {prompts.map(([Icon, title, sub, prompt, color]) => (
                    <button key={title} onClick={() => send(prompt)}>
                      <span className={"tile " + color}>
                        <Icon size={22} />
                      </span>
                      <span>
                        <b>{title}</b>
                        <small>{sub}</small>
                      </span>
                      <ArrowUpRight size={17} />
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              messages.map((m, i) =>
                m.user ? (
                  <div className="user" key={i}>
                    {m.user}
                  </div>
                ) : (
                  <article key={i}>
                    <img src="/favicon.svg" alt="Genie" width="30" />
                    <div className="answer">
                      {!!m.trace?.length && (
                        <div className="trace">
                          {m.trace.map((t, j) => (
                            <span
                              key={j}
                              className={t.ok === false ? "error" : ""}
                            >
                              {t.ok ? (
                                <Check size={14} />
                              ) : t.ok === false ? (
                                <X size={14} />
                              ) : (
                                "…"
                              )}
                              {t.name}
                              {t.total != null
                                ? " · " + money(t.total)
                                : t.matches != null
                                  ? " · " + t.matches
                                  : ""}
                            </span>
                          ))}
                        </div>
                      )}
                      {m.text ||
                        (!m.error && busy && i === messages.length - 1
                          ? "Working…"
                          : null)}
                      {m.error && <p className="error">{m.error}</p>}
                      {m.dishes?.map((d) => (
                        <div className="result between" key={d.id}>
                          <div>
                            <b>
                              {d.name} · {money(d.price)}
                            </b>
                            <small>
                              {d.restaurant} · ★ {d.rating} · {d.eta_minutes}{" "}
                              min
                            </small>
                            <small>
                              {d.veg_type} · Spice {d.spice_level}/5{" "}
                              {d.allergens.length
                                ? " · Contains " + d.allergens.join(", ")
                                : ""}
                            </small>
                          </div>
                          <button
                            className="link"
                            onClick={() => send("Add " + d.id)}
                          >
                            + Add
                          </button>
                        </div>
                      ))}
                      {m.restaurants?.map((r) => (
                        <button
                          className="result between w-full text-left"
                          key={r.id}
                          onClick={() => send("Menu " + r.id)}
                        >
                          <span>
                            <b>{r.name}</b>
                            <small>
                              {r.cuisine} · ★ {r.rating}
                            </small>
                          </span>
                          <span className="link">Menu →</span>
                        </button>
                      ))}
                      {m.confirmation_required && (
                        <div className="result">
                          {!m.confirmation_required.again && (
                            <>
                              <Summary cart={m.confirmation_required} />
                              {m.confirmation_required.delivery_address && (
                                <small>
                                  Deliver to{" "}
                                  {m.confirmation_required.delivery_address}
                                </small>
                              )}
                            </>
                          )}
                          {i === messages.length - 1 && pending && (
                            <button className="primary" onClick={approve}>
                              {preview?.again ? "Confirm again" : "Place order"}{" "}
                              · {money(cart.total)}
                            </button>
                          )}
                        </div>
                      )}
                      {m.order && (
                        <small>
                          #{m.order.order_id} · {m.order.status}
                        </small>
                      )}
                    </div>
                  </article>
                ),
              )
            )}
            <div ref={end} />
          </div>
          <div className="composer">
            {error && (
              <p role="alert" className="error">
                {error}
              </p>
            )}
            <form
              onSubmit={(e) => {
                e.preventDefault();
                send(input);
              }}
            >
              <input
                maxLength={1200}
                aria-label="Message Genie"
                placeholder="Ask Genie for food, restaurants, or dishes…"
                value={input}
                onChange={(e) => type(e.target.value)}
              />
              <button disabled={busy} aria-label="Send message">
                <ArrowUp size={23} />
              </button>
            </form>
            <small>
              <ShieldCheck size={15} />
              Orders are placed only after your confirmation.
            </small>
          </div>
        </section>
        {open && <div className="scrim" onClick={() => toggle(false)} />}
        <aside className={"panel " + (open ? "open" : "")}>
          <div className="bar">
            <ShoppingBag size={21} />
            <h2>Your cart</h2>
            <span className="count">{count}</span>
            <button
              className="mobile ml-auto"
              aria-label="Close cart"
              onClick={() => toggle(false)}
            >
              <X />
            </button>
          </div>
          <div className="scroll">
            {!count && !orders.length ? (
              <div className="empty">
                <Bag />
                <h3>Your cart is empty</h3>
                <p>
                  Ask Genie to find your next meal.
                  <br />
                  Your picks will appear here.
                </p>
              </div>
            ) : (
              <>
                {count > 0 && (
                  <div className="basket">
                    <h3>{cart.items[0].restaurant}</h3>
                    {cart.items.map((i) => (
                      <div className="item" key={i.id}>
                        <b>{i.name}</b>
                        <div className="between">
                          <div className="qty">
                            <button
                              aria-label={"Decrease " + i.name}
                              disabled={busy}
                              onClick={() => edit(i, i.quantity - 1)}
                            >
                              <Minus size={15} />
                            </button>
                            {i.quantity}
                            <button
                              aria-label={"Increase " + i.name}
                              disabled={busy}
                              onClick={() => edit(i, i.quantity + 1)}
                            >
                              <Plus size={15} />
                            </button>
                          </div>
                          {money(i.price * i.quantity)}
                        </div>
                      </div>
                    ))}
                    <div className="between">
                      Delivery ETA <span>{cart.eta_minutes} min</span>
                    </div>
                    <h3 className="between">
                      Total <em>{money(cart.total)}</em>
                    </h3>
                    <small className="warning">
                      {pending
                        ? "Awaiting confirmation"
                        : "Review before placing your order"}
                    </small>
                    <button
                      className="primary"
                      disabled={busy}
                      onClick={() =>
                        pending ? approve() : send("Preview cart")
                      }
                    >
                      {pending
                        ? preview?.again
                          ? "Confirm again"
                          : "Place order"
                        : "Preview order"}
                    </button>
                  </div>
                )}
                {orders.map((o) => (
                  <div className="basket" key={o.order_id}>
                    <small>Order #{o.order_id}</small>
                    <b
                      className={o.status === "CANCELLED" ? "error" : "success"}
                    >
                      {o.status.replaceAll("_", " ")}
                    </b>
                    <Summary cart={o} />
                    {o.cancellable && (
                      <button
                        className="error"
                        onClick={() => send("Cancel " + o.order_id)}
                      >
                        Cancel order
                      </button>
                    )}
                  </div>
                ))}
              </>
            )}
          </div>
          <button className="delivery" onClick={() => setMode("Profile")}>
            <MapPin size={19} />
            <span>
              <small>Deliver to</small>
              <b>{profile.address ?? "Add delivery address"}</b>
            </span>
            <ChevronDown size={16} />
          </button>
        </aside>
      </main>
      {mode && (
        <Account mode={mode} set={setMode} profile={profile} email={email} />
      )}
    </>
  );
}
