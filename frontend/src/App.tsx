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
  X,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import Account from "./Profile";
import PasswordReset from "./PasswordReset";
import McpSetup from "./McpSetup";
import {
  api,
  auth,
  money,
  stream,
  type Cart,
  type ChatAction,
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
  dishes?: Item[];
  restaurants?: { id: string; name: string; cuisine: string; rating: number }[];
  confirmation_required?: Cart & { again?: boolean; delivery_address?: string };
  cart_switch_required?: { version: number };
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
  const [resetToken, setResetToken] = useState(
    () =>
      new URLSearchParams(location.hash.slice(1)).get("reset-password") ?? "",
  );
  const [session, setSession] = useState<{ email: string; profile: Profile }>(),
    [checking, setChecking] = useState(() => !!auth()),
    [sessionError, setSessionError] = useState(""),
    [mode, setMode] = useState("Sign in");
  useEffect(() => {
    const openResetLink = () => {
      const token = new URLSearchParams(location.hash.slice(1)).get(
        "reset-password",
      );
      if (token === null) return;
      setResetToken(token);
      history.replaceState(
        history.state,
        "",
        location.pathname + location.search,
      );
    };
    openResetLink();
    window.addEventListener("hashchange", openResetLink);
    return () => window.removeEventListener("hashchange", openResetLink);
  }, []);
  useEffect(() => {
    if (!auth()) return;
    api("session")
      .then(setSession)
      .catch(() =>
        setSessionError("Unable to check your session. Reload to try again."),
      )
      .finally(() => setChecking(false));
  }, []);
  if (session && !resetToken)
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
        {resetToken || mode === "Forgot password" ? (
          <PasswordReset
            token={resetToken}
            back={(updated) => {
              if (updated) {
                setSession(undefined);
                setSessionError("");
              }
              setResetToken("");
              setMode("Sign in");
            }}
          />
        ) : checking ? (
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
  async function send(
    input: string | ChatAction,
    displayText = typeof input === "string" ? input : "",
  ) {
    if (!displayText.trim() || busy) return;
    toggle(false);
    loading(true);
    type("");
    fail("");
    const msg: Message = { text: "" };
    const cards: Pick<Message, "dishes" | "restaurants"> = {};
    let cartUpdated = false;
    const next = [...messages, { user: displayText }];
    show([...next, msg]);
    try {
      const turn =
        typeof input === "string" ? { text: input } : { action: input };
      await stream(turn, context.current, (kind, d) => {
        if (kind === "tool_start" || kind === "tool_result") return;
        if (kind === "dishes" || kind === "restaurants") {
          cards[kind] = d;
          return;
        }
        if (kind === "done") {
          context.current = d.context;
          Object.assign(msg, cards);
          if (
            d.provider_error &&
            !msg.text &&
            !msg.error &&
            !cartUpdated &&
            !msg.dishes?.length &&
            !msg.restaurants?.length &&
            !msg.confirmation_required &&
            !msg.cart_switch_required &&
            !msg.order
          ) {
            msg.text = "Please try again.";
          }
        }
        if (kind === "message_delta") msg.text += d;
        if (kind === "cart_update") {
          cartUpdated = true;
          setCart(d);
        }
        if (kind === "delivery_address")
          setProfile((current) => ({ ...current, address: d }));
        if (
          [
            "confirmation_required",
            "cart_switch_required",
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
          expected_version: cart.version,
        }),
      );
      context.current = "";
    } catch (e) {
      fail((e as Error).message);
      await refresh();
    } finally {
      loading(false);
    }
  }
  const count = cart.items.reduce((a, i) => a + i.quantity, 0);
  const approve = () => {
    if (preview) {
      void send(
        { kind: "place_order", cart_version: preview.version },
        preview.again ? "Confirm again" : "Place order",
      );
    }
  };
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
                    <button
                      key={title}
                      onClick={() =>
                        send(
                          {
                            kind: "search",
                            query: prompt,
                            mode:
                              title === "Restaurants nearby"
                                ? "restaurants"
                                : "search",
                          },
                          prompt,
                        )
                      }
                    >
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
                            {cart.items.length > 0 &&
                              cart.items[0].restaurant_id !==
                                d.restaurant_id && (
                                <small>
                                  From a different restaurant than your cart
                                </small>
                              )}
                          </div>
                          <button
                            className="link"
                            onClick={() =>
                              send(
                                { kind: "add_item", dish_id: d.id },
                                "Add " + d.name,
                              )
                            }
                          >
                            + Add
                          </button>
                        </div>
                      ))}
                      {m.restaurants?.map((r) => (
                        <button
                          className="result between w-full text-left"
                          key={r.id}
                          onClick={() =>
                            send("Menu " + r.id, "Show the menu for " + r.name)
                          }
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
                      {m.cart_switch_required &&
                        m === messages.at(-1) &&
                        m.cart_switch_required.version === cart.version && (
                          <div className="flex flex-wrap gap-2">
                            <button
                              className="primary"
                              disabled={busy}
                              onClick={() =>
                                send(
                                  {
                                    kind: "replace_cart",
                                    cart_version: cart.version,
                                  },
                                  "Replace cart",
                                )
                              }
                            >
                              Replace cart
                            </button>
                            <button
                              className="link"
                              disabled={busy}
                              onClick={() =>
                                send(
                                  {
                                    kind: "keep_cart",
                                    cart_version: cart.version,
                                  },
                                  "Keep current cart",
                                )
                              }
                            >
                              Keep current cart
                            </button>
                          </div>
                        )}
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
                        pending
                          ? approve()
                          : send({ kind: "preview_cart" }, "Preview cart")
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
