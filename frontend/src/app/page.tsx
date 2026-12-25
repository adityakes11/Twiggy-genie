"use client";

import Image from "next/image";
import {
  FormEvent,
  PointerEvent as ReactPointerEvent,
  ReactNode,
  useCallback,
  useEffect,
  useState,
} from "react";
import {
  apiRequest,
  Cart,
  Diet,
  errorMessage,
  Order,
  OrderPreview,
  Profile,
  streamGenieReply,
  StreamEvent,
} from "@/lib/api";

type Message = {
  id: string;
  role: "user" | "assistant";
  content: string;
};

type TraceItem = {
  id: string;
  kind: "call" | "result";
  name: string;
  details: string;
};

type SearchDish = {
  id: string;
  name: string;
  veg_type: "veg" | "egg" | "nonveg";
  price: number;
  rating: number;
};

type SearchRestaurant = {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  rating: number;
  is_open: boolean;
  estimated_delivery_minutes: number;
  dishes: SearchDish[];
};

const DIETS: Array<{ value: Diet; label: string }> = [
  { value: "veg", label: "Vegetarian" },
  { value: "jain", label: "Jain" },
  { value: "eggetarian", label: "Eggetarian" },
  { value: "nonveg", label: "Non-vegetarian" },
];

export default function Home() {
  const [token, setToken] = useState<string | null>(null);
  const [profile, setProfile] = useState<Profile | null>(null);
  const [authLoading, setAuthLoading] = useState(true);
  const [cart, setCart] = useState<Cart | null>(null);
  const [orders, setOrders] = useState<Order[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [preview, setPreview] = useState<OrderPreview | null>(null);
  const [pendingApproval, setPendingApproval] = useState(false);
  const [messages, setMessages] = useState<Message[]>([]);
  const [trace, setTrace] = useState<TraceItem[]>([]);
  const [searchResults, setSearchResults] = useState<SearchRestaurant[]>([]);
  const [cartOpen, setCartOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [savingProfile, setSavingProfile] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    const savedToken = window.localStorage.getItem("twiggy-token");
    if (savedToken) {
      window.setTimeout(() => setToken(savedToken), 0);
    } else {
      window.setTimeout(() => setAuthLoading(false), 0);
    }
  }, []);

  const refreshCart = useCallback(async (authToken: string) => {
    const currentCart = await apiRequest<Cart>("/api/cart", authToken);
    setCart(currentCart);
  }, []);

  const refreshOrders = useCallback(async (authToken: string) => {
    const currentOrders = await apiRequest<Order[]>("/api/orders", authToken);
    setOrders(currentOrders);
  }, []);

  useEffect(() => {
    if (!token) return;
    let active = true;
    const refresh = async () => {
      try {
        const [currentProfile, currentCart, currentOrders] = await Promise.all([
          apiRequest<Profile>("/api/profile", token),
          apiRequest<Cart>("/api/cart", token),
          apiRequest<Order[]>("/api/orders", token),
        ]);
        if (active) {
          setProfile(currentProfile);
          setCart(currentCart);
          setOrders(currentOrders);
          setAuthLoading(false);
        }
      } catch (requestError) {
        if (active) {
          setError(errorMessage(requestError));
          setAuthLoading(false);
          if (requestError instanceof Error && "status" in requestError && requestError.status === 401) {
            window.localStorage.removeItem("twiggy-token");
            setToken(null);
          }
        }
      }
    };
    void refresh();
    const interval = window.setInterval(() => void refresh(), 5000);
    return () => {
      active = false;
      window.clearInterval(interval);
    };
  }, [token]);

  const acceptToken = (newToken: string, newProfile: Profile) => {
    window.localStorage.setItem("twiggy-token", newToken);
    setToken(newToken);
    setProfile(newProfile);
    setAuthLoading(false);
    setError("");
  };

  const logout = () => {
    window.localStorage.removeItem("twiggy-token");
    setToken(null);
    setProfile(null);
    setCart(null);
    setOrders([]);
    setConversationId(null);
    setPreview(null);
    setPendingApproval(false);
    setMessages([]);
    setTrace([]);
    setNotice("");
    setError("");
  };

  const sendMessage = async (value: string) => {
    const message = value.trim();
    if (!token || !message || busy) return;
    setDraft("");
    setBusy(true);
    setError("");
    setNotice("");
    setPendingApproval(false);
    if (/^\s*no(?:\s+thanks)?[.! ]*\s*$/i.test(message)) setPreview(null);
    setTrace([]);
    setSearchResults([]);
    const userMessage: Message = {
      id: crypto.randomUUID(),
      role: "user",
      content: message,
    };
    const assistantId = crypto.randomUUID();
    setMessages((current) => [
      ...current,
      userMessage,
      { id: assistantId, role: "assistant", content: "" },
    ]);

    try {
      await streamGenieReply(
        token,
        conversationId,
        message,
        (streamEvent: StreamEvent) => {
          const { event, data } = streamEvent;
          if (event === "session" && typeof data.conversation_id === "string") {
            setConversationId(data.conversation_id);
          } else if (event === "token" && typeof data.text === "string") {
            setMessages((current) =>
              current.map((item) =>
                item.id === assistantId
                  ? { ...item, content: item.content + data.text }
                  : item,
              ),
            );
          } else if (event === "tool_call" || event === "tool_result") {
            const name =
              typeof data.name === "string" ? data.name : "Commerce tool";
            if (
              event === "tool_call" &&
              ["add_to_cart", "update_cart_quantity", "remove_from_cart", "set_order_constraints"].includes(name)
            ) {
              setPreview(null);
            }
            setTrace((current) => [
              ...current,
              {
                id: crypto.randomUUID(),
                kind: event === "tool_call" ? "call" : "result",
                name,
                details: JSON.stringify(
                  data.arguments ?? data.result ?? data.error ?? {},
                  null,
                  2,
                ),
              },
            ]);
            if (event === "tool_result" && name === "search_restaurants") {
              setSearchResults(parseSearchResults(data.result));
            }
            if (event === "tool_result" && name === "place_order" && data.result) {
              setPreview(null);
              setNotice("Order placed. You can follow its delivery status below.");
            } else if (event === "tool_result" && name === "place_order" && data.error) {
              setPreview(null);
            }
          } else if (event === "preview" && typeof data.preview === "object") {
            const orderPreview = data.preview as OrderPreview;
            setPreview(orderPreview);
            setCart(orderPreview.cart);
          } else if (event === "approval_required") {
            setPendingApproval(true);
          } else if (event === "error") {
            const code = data.code;
            const errorText =
              code === "rate_limited"
                ? "Genie is rate limited right now. Please wait a moment and try again."
                : typeof data.message === "string"
                  ? data.message
                  : "Genie could not complete that request.";
            setError(errorText);
            setMessages((current) =>
              current.map((item) =>
                item.id === assistantId && !item.content
                  ? { ...item, content: errorText }
                  : item,
              ),
            );
          }
        },
      );
    } catch (requestError) {
      const messageText = errorMessage(requestError);
      setError(messageText);
      setMessages((current) =>
        current.map((item) =>
          item.id === assistantId ? { ...item, content: messageText } : item,
        ),
      );
    } finally {
      setBusy(false);
      try {
        await Promise.all([refreshCart(token), refreshOrders(token)]);
      } catch (requestError) {
        setError(errorMessage(requestError));
      }
    }
  };

  const approveHighValue = async () => {
    if (!token || !conversationId || !pendingApproval) return;
    setBusy(true);
    setError("");
    try {
      const order = await apiRequest<Order>(
        `/api/genie/conversations/${conversationId}/approve-high-value`,
        token,
        { method: "POST" },
      );
      setPendingApproval(false);
      setPreview(null);
      setNotice(`Order #${order.id} approved and placed.`);
      await Promise.all([refreshCart(token), refreshOrders(token)]);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusy(false);
    }
  };

  const saveProfile = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!token || !profile) return;
    const form = new FormData(event.currentTarget);
    const latitude = parseOptionalNumber(form.get("latitude"));
    const longitude = parseOptionalNumber(form.get("longitude"));
    setSavingProfile(true);
    setError("");
    setNotice("");
    try {
      const updatedProfile = await apiRequest<Profile>("/api/profile", token, {
        method: "PATCH",
        body: JSON.stringify({
          address: String(form.get("address") ?? "").trim() || null,
          city: String(form.get("city") ?? "").trim(),
          latitude,
          longitude,
          diet: String(form.get("diet")) as Diet,
          allergens: splitAllergens(String(form.get("allergens") ?? "")),
          default_budget: Number(form.get("default_budget")),
        }),
      });
      setProfile(updatedProfile);
      setNotice("Your profile was updated.");
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setSavingProfile(false);
    }
  };

  const cancelOrder = async (orderId: number) => {
    if (!token) return;
    setError("");
    try {
      await apiRequest<Order>(`/api/orders/${orderId}/cancel`, token, {
        method: "POST",
      });
      setNotice(`Order #${orderId} cancelled.`);
      await refreshOrders(token);
    } catch (requestError) {
      setError(errorMessage(requestError));
    }
  };

  if (authLoading) {
    return (
      <main className="grid min-h-screen place-items-center px-4">
        <p className="text-sm font-semibold text-emerald-800">Loading your Twiggy account…</p>
      </main>
    );
  }

  if (!token || !profile) {
    return (
      <AuthScreen
        onAuthenticated={acceptToken}
        error={error}
        setError={setError}
      />
    );
  }

  return (
    <main className="app-shell">
      <div className="app-container">
        <header className="site-header">
          <div className="brand-lockup">
            <div className="brand-mark" aria-hidden="true">
              ✦
            </div>
            <div>
              <p className="brand-name">Twiggy Genie</p>
              <p className="brand-tagline">A little magic for your meal.</p>
            </div>
          </div>
          <div className="header-actions">
            <span className="header-account">
              <strong>{profile.email}</strong>
              <p>{profile.city}</p>
            </span>
            <button
              className="button button-muted cart-trigger"
              type="button"
              aria-controls="cart-sheet"
              aria-expanded={cartOpen}
              onClick={() => setCartOpen(true)}
            >
              Basket <span aria-label={`${cart?.items.length ?? 0} items`}>{cart?.items.length ?? 0}</span>
            </button>
            <button className="button button-muted" onClick={logout}>
              Log out
            </button>
          </div>
        </header>

        {(error || notice) && (
          <div
            className={`notice-banner${error ? " is-error" : ""}`}
            role={error ? "alert" : "status"}
          >
            {error || notice}
            {error && (
              <button
                className="notice-dismiss"
                onClick={() => setError("")}
              >
                Dismiss
              </button>
            )}
          </div>
        )}

        <div className="workspace-grid">
          <section className="chat-panel" aria-label="Genie ordering chat">
            <div className="chat-header">
              <p className="eyebrow">Your late-night genie</p>
              <h1 className="chat-title">What sounds good today?</h1>
              <p className="chat-description">
                Tell me what you’re craving. I’ll check your profile and show the
                full cart before ordering.
              </p>
            </div>

            <div className="chat-messages" aria-live="polite">
              {messages.length === 0 && (
                <div className="chat-empty-prompt">
                  Try: “Something spicy under ₹300, delivered in 30 minutes, no
                  peanuts.”
                </div>
              )}
              {messages.map((message) => (
                <div
                  key={message.id}
                  className={`message-row${message.role === "user" ? " is-user" : ""}`}
                >
                  <p className="message-bubble">
                    {message.content || (busy ? "…" : "")}
                  </p>
                </div>
              ))}
              {searchResults.length > 0 && (
                <section className="search-results" aria-label="Restaurant matches">
                  <h2 className="search-results-heading">A few good finds</h2>
                  {searchResults.map((restaurant) => (
                    <RestaurantCard key={restaurant.id} restaurant={restaurant} />
                  ))}
                </section>
              )}
              {pendingApproval && (
                <div className="approval-card">
                  <p className="approval-title">This order is over ₹2,000.</p>
                  <p className="approval-copy">
                    You reviewed the preview. Approve here to place it.
                  </p>
                  <button
                    className="button"
                    disabled={busy}
                    onClick={() => void approveHighValue()}
                  >
                    {busy ? "Approving…" : "Approve order"}
                  </button>
                </div>
              )}
            </div>

            {trace.length > 0 && (
              <details className="tool-trace">
                <summary>Tool activity ({trace.length})</summary>
                <ol className="mt-3 max-h-48 space-y-2 overflow-y-auto">
                  {trace.map((item) => (
                    <li key={item.id} className="tool-trace-item">
                      <p className="tool-trace-title">
                        {item.kind === "call" ? "Calling" : "Result"} · {item.name}
                      </p>
                      <pre className="tool-trace-details overflow-x-auto whitespace-pre-wrap break-words">
                        {item.details}
                      </pre>
                    </li>
                  ))}
                </ol>
              </details>
            )}

            {preview && (
              <div className="order-preview">
                <div className="order-preview-head">
                  <div>
                    <p className="font-bold">Order preview</p>
                    <p className="subtle-copy">
                      {preview.cart.restaurant_name || "Your restaurant"}
                    </p>
                  </div>
                  <p className="order-preview-total">₹{preview.cart.total}</p>
                </div>
                <ul className="preview-items">
                  {preview.cart.items.map((item) => (
                    <li key={item.dish.id} className="preview-item">
                      <span>
                        {item.quantity} × {item.dish.name}
                      </span>
                      <span>₹{item.line_total}</span>
                    </li>
                  ))}
                </ul>
                {preview.requires_additional_confirmation && (
                  <p className="subtle-copy">
                    This requires a separate approval after you confirm the preview.
                  </p>
                )}
                <div className="preview-actions">
                  <button
                    className="button"
                    disabled={busy}
                    onClick={() => void sendMessage("yes")}
                  >
                    {preview.requires_additional_confirmation
                      ? "Yes, continue to approval"
                      : "Yes, place this order"}
                  </button>
                  <button
                    className="button button-muted"
                    disabled={busy}
                    onClick={() => void sendMessage("no")}
                  >
                    Cancel preview
                  </button>
                </div>
              </div>
            )}

            <form
              className="chat-composer"
              onSubmit={(event) => {
                event.preventDefault();
                void sendMessage(draft);
              }}
            >
              <label className="sr-only" htmlFor="chat-message">
                Message Genie
              </label>
              <textarea
                id="chat-message"
                className="chat-input"
                placeholder="Ask for a dish, make an edit, or reply yes…"
                rows={1}
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
              />
              <button
                className="button"
                disabled={busy || !draft.trim()}
                type="submit"
              >
                {busy ? "…" : "Send"}
              </button>
            </form>
          </section>

          {cartOpen && (
            <button
              className="cart-scrim"
              type="button"
              aria-label="Close basket"
              onClick={() => setCartOpen(false)}
            />
          )}
          <aside
            id="cart-sheet"
            className={`side-rail${cartOpen ? " is-open" : ""}`}
            aria-label="Basket and order details"
          >
            <section className="cart-panel">
              <div className="section-header">
                <div>
                  <p className="eyebrow">Live cart</p>
                  <h2 className="section-title">
                    {cart?.restaurant_name || "Your basket"}
                  </h2>
                </div>
                <span className="count-chip">
                  {cart?.items.length ?? 0} items
                </span>
                <button
                  className="button button-muted cart-close"
                  type="button"
                  aria-label="Close basket"
                  onClick={() => setCartOpen(false)}
                >
                  Close
                </button>
              </div>
              {cart && cart.items.length > 0 ? (
                <>
                  <ul className="cart-items">
                    {cart.items.map((item) => (
                      <li key={item.dish.id} className="cart-item">
                        <span>
                          {item.quantity} × {item.dish.name}
                        </span>
                        <span>₹{item.line_total}</span>
                      </li>
                    ))}
                  </ul>
                  <div className="cart-total">
                    <span>Total</span>
                    <span>₹{cart.total}</span>
                  </div>
                  {preview && (
                    <p className="subtle-copy">
                      Preview expires at{" "}
                      {new Date(preview.expires_at).toLocaleTimeString()}.
                    </p>
                  )}
                  {!preview && (
                    <p className="subtle-copy">
                      Ask Genie to preview your basket before placing an order.
                    </p>
                  )}
                </>
              ) : (
                <p className="cart-empty">
                  Your basket is empty. Tell Genie what you’d like.
                </p>
              )}
            </section>

            <ProfileCard
              profile={profile}
              saving={savingProfile}
              onSave={saveProfile}
            />

            <section className="cart-panel">
              <div className="section-header">
                <div>
                  <p className="eyebrow">Delivery</p>
                  <h2 className="section-title">Your orders</h2>
                </div>
                <span className="subtle-copy">Updates every 5 sec</span>
              </div>
              {orders.length === 0 ? (
                <p className="empty-orders">
                  New orders and delivery updates will show here.
                </p>
              ) : (
                <ul className="order-list">
                  {orders.map((order) => (
                    <li key={order.id} className="order-card">
                      <div className="order-card-heading">
                        <p>Order #{order.id}</p>
                        <StatusBadge status={order.status} />
                      </div>
                      <p className="order-summary">
                        ₹{order.total} ·{" "}
                        {order.items.map((item) => item.dish_name).join(", ")}
                      </p>
                      <OrderProgress status={order.status} />
                      {canCancel(order.status) && (
                        <button
                          className="cancel-order"
                          onClick={() => void cancelOrder(order.id)}
                        >
                          Cancel order
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </aside>
        </div>
      </div>
    </main>
  );
}

function AuthScreen({
  onAuthenticated,
  error,
  setError,
}: {
  onAuthenticated: (token: string, profile: Profile) => void;
  error: string;
  setError: (message: string) => void;
}) {
  const [signup, setSignup] = useState(false);
  const [busy, setBusy] = useState(false);

  const moveHero = (event: ReactPointerEvent<HTMLElement>) => {
    if (
      event.pointerType === "touch" ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    ) {
      return;
    }
    const bounds = event.currentTarget.getBoundingClientRect();
    const x = (event.clientX - bounds.left) / bounds.width - 0.5;
    const y = (event.clientY - bounds.top) / bounds.height - 0.5;
    event.currentTarget.style.setProperty("--hero-tilt-x", `${y * -4}deg`);
    event.currentTarget.style.setProperty("--hero-tilt-y", `${x * 5}deg`);
  };

  const resetHero = (event: ReactPointerEvent<HTMLElement>) => {
    event.currentTarget.style.setProperty("--hero-tilt-x", "0deg");
    event.currentTarget.style.setProperty("--hero-tilt-y", "0deg");
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const credentials = {
      email: String(form.get("email") ?? "").trim(),
      password: String(form.get("password") ?? ""),
    };
    setBusy(true);
    setError("");
    try {
      if (signup) {
        const result = await apiRequest<{
          token: string;
          profile: Profile;
        }>("/api/auth/signup", "", {
          method: "POST",
          body: JSON.stringify({
            ...credentials,
            address: String(form.get("address") ?? "").trim(),
            city: String(form.get("city") ?? "").trim(),
            latitude: parseOptionalNumber(form.get("latitude")),
            longitude: parseOptionalNumber(form.get("longitude")),
            diet: String(form.get("diet")) as Diet,
            allergens: splitAllergens(String(form.get("allergens") ?? "")),
            default_budget: Number(form.get("default_budget")),
          }),
        });
        onAuthenticated(result.token, result.profile);
      } else {
        const result = await apiRequest<{
          token: string;
          profile: Profile;
        }>("/api/auth/login", "", {
          method: "POST",
          body: JSON.stringify(credentials),
        });
        onAuthenticated(result.token, result.profile);
      }
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="auth-page">
      <div className="auth-layout">
        <section
          className="auth-hero"
          onPointerMove={moveHero}
          onPointerLeave={resetHero}
        >
          <div className="auth-brand">
            <span className="auth-brand-mark" aria-hidden="true">✦</span>
            <span>Twiggy Genie</span>
          </div>
          <div className="hero-stage" aria-hidden="true">
            <div className="hero-scene">
              <span className="hero-food hero-food-one">
                <Image src="/food/curry-rice.png" alt="" width={100} height={100} priority />
              </span>
              <span className="hero-food hero-food-two">
                <Image src="/food/dumpling.png" alt="" width={100} height={100} priority />
              </span>
              <span className="hero-food hero-food-three">
                <Image src="/food/sushi.png" alt="" width={100} height={100} />
              </span>
              <span className="hero-food hero-food-four">
                <Image src="/food/pizza.png" alt="" width={100} height={100} />
              </span>
              <div className="hero-lamp">
                <span className="lamp-handle" />
                <span className="lamp-spout" />
                <span className="lamp-neck" />
                <span className="lamp-body" />
                <span className="lamp-finial" />
                <span className="lamp-base" />
              </div>
            </div>
          </div>
          <div className="auth-hero-copy">
            <p className="auth-kicker">Good food. Thoughtful choices.</p>
            <h1 className="auth-title">
              A little
              <br />
              midnight magic.
            </h1>
            <p className="auth-description">
              Tell Genie what you’re craving. Your preferences and allergies stay
              in the loop, and you’ll always see the order before it’s placed.
            </p>
          </div>
          <p className="auth-footnote">The night is young. Let’s find your next favorite.</p>
        </section>

        <section className="auth-form-panel">
          <p className="eyebrow">{signup ? "Get started" : "Welcome back"}</p>
          <h2 className="auth-title">
            {signup ? "Create your account" : "Log in to Twiggy"}
          </h2>
          {error && (
            <p role="alert" className="notice-banner is-error">
              {error}
            </p>
          )}
          <form className="auth-form" onSubmit={submit}>
            <Field label="Email">
              <input
                className="input"
                autoComplete="email"
                name="email"
                required
                type="email"
              />
            </Field>
            <Field label="Password">
              <input
                className="input"
                autoComplete={signup ? "new-password" : "current-password"}
                minLength={signup ? 8 : undefined}
                name="password"
                required
                type="password"
              />
            </Field>
            {signup && (
              <>
                <Field label="Delivery address">
                  <input className="input" name="address" required minLength={3} />
                </Field>
                <div className="auth-form-grid">
                  <Field label="City">
                    <input className="input" name="city" defaultValue="Bengaluru" required />
                  </Field>
                  <Field label="Default budget (₹)">
                    <input
                      className="input"
                      name="default_budget"
                      type="number"
                      min="0"
                      defaultValue="500"
                      required
                    />
                  </Field>
                </div>
                <Field label="Diet">
                  <DietSelect name="diet" defaultValue="veg" />
                </Field>
                <Field label="Allergens (comma separated)">
                  <input
                    className="input"
                    name="allergens"
                    placeholder="peanuts, dairy"
                  />
                </Field>
                <div className="auth-form-grid">
                  <Field label="Latitude (optional)">
                    <input className="input" name="latitude" type="number" step="any" />
                  </Field>
                  <Field label="Longitude (optional)">
                    <input className="input" name="longitude" type="number" step="any" />
                  </Field>
                </div>
              </>
            )}
            <button className="button w-full" disabled={busy} type="submit">
              {busy ? "Please wait…" : signup ? "Create account" : "Log in"}
            </button>
          </form>
          <p className="auth-switch">
            {signup ? "Already have an account?" : "New to Twiggy?"}{" "}
            <button
              onClick={() => {
                setSignup(!signup);
                setError("");
              }}
              type="button"
            >
              {signup ? "Log in" : "Create account"}
            </button>
          </p>
        </section>
      </div>
    </main>
  );
}

function ProfileCard({
  profile,
  saving,
  onSave,
}: {
  profile: Profile;
  saving: boolean;
  onSave: (event: FormEvent<HTMLFormElement>) => void;
}) {
  return (
    <details className="cart-panel profile-details">
      <summary className="profile-summary">
        <p className="eyebrow">Your preferences</p>
        <span className="profile-summary-title">Profile & delivery details</span>
        <span className="subtle-copy">
          {profile.diet} · ₹{profile.default_budget} usual budget
        </span>
      </summary>
      <form className="profile-form" onSubmit={onSave}>
        <Field label="Address">
          <input
            className="input"
            defaultValue={profile.address ?? ""}
            name="address"
            required
          />
        </Field>
        <div className="auth-form-grid">
          <Field label="City">
            <input className="input" defaultValue={profile.city} name="city" required />
          </Field>
          <Field label="Budget (₹)">
            <input
              className="input"
              defaultValue={profile.default_budget}
              min="0"
              name="default_budget"
              type="number"
              required
            />
          </Field>
        </div>
        <Field label="Diet">
          <DietSelect defaultValue={profile.diet} name="diet" />
        </Field>
        <Field label="Allergens (comma separated)">
          <input
            className="input"
            defaultValue={profile.allergens.join(", ")}
            name="allergens"
          />
        </Field>
        <div className="auth-form-grid">
          <Field label="Latitude">
            <input
              className="input"
              defaultValue={profile.latitude ?? ""}
              name="latitude"
              step="any"
              type="number"
            />
          </Field>
          <Field label="Longitude">
            <input
              className="input"
              defaultValue={profile.longitude ?? ""}
              name="longitude"
              step="any"
              type="number"
            />
          </Field>
        </div>
        <button
          className="button w-full"
          disabled={saving}
          type="submit"
        >
          {saving ? "Saving…" : "Save profile"}
        </button>
      </form>
    </details>
  );
}

function Field({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <label className="field-label">
      <span>{label}</span>
      {children}
    </label>
  );
}

function DietSelect({
  name,
  defaultValue,
}: {
  name: string;
  defaultValue: Diet;
}) {
  return (
    <select className="input" defaultValue={defaultValue} name={name}>
      {DIETS.map((diet) => (
        <option key={diet.value} value={diet.value}>
          {diet.label}
        </option>
      ))}
    </select>
  );
}

function StatusBadge({ status }: { status: string }) {
  const delivered = status === "DELIVERED";
  const cancelled = status === "CANCELLED";
  return (
    <span className={`status-chip${delivered ? " is-delivered" : ""}${cancelled ? " is-cancelled" : ""}`}>
      {status.replaceAll("_", " ")}
    </span>
  );
}

function OrderProgress({ status }: { status: string }) {
  const stages = [
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
  ];
  const labels = ["Placed", "Accepted", "Preparing", "On the way", "Delivered"];
  const currentStage = stages.indexOf(status);

  if (status === "CANCELLED") {
    return <p className="subtle-copy">This order was cancelled.</p>;
  }

  return (
    <ol className="order-progress" aria-label="Order progress">
      {stages.map((stage, index) => {
        const complete = currentStage >= 0 && index < currentStage;
        const current = index === currentStage;
        return (
          <li
            key={stage}
            className={`progress-step${complete ? " is-complete" : ""}${current ? " is-current" : ""}`}
            aria-current={current ? "step" : undefined}
          >
            <span className="progress-marker" aria-hidden="true">
              {complete ? "✓" : index + 1}
            </span>
            <span className="progress-label">{labels[index]}</span>
          </li>
        );
      })}
    </ol>
  );
}

function RestaurantCard({ restaurant }: { restaurant: SearchRestaurant }) {
  return (
    <article className="food-card">
      <div className="food-artwork">
        <FoodArtwork dishName={restaurant.dishes[0]?.name ?? ""} cuisine={restaurant.cuisine} />
      </div>
      <div className="food-card-copy">
        <div className="food-card-heading">
          <div>
            <h3 className="food-card-title">{restaurant.name}</h3>
            <p className="food-card-cuisine">
              {restaurant.cuisine} · {restaurant.city}
            </p>
          </div>
          <span className={`status-chip${restaurant.is_open ? " is-delivered" : " is-cancelled"}`}>
            {restaurant.is_open ? "Open" : "Closed"}
          </span>
        </div>
        <div className="food-card-stats">
          <span>★ {restaurant.rating.toFixed(1)}</span>
          <span>{restaurant.estimated_delivery_minutes} min</span>
        </div>
        {restaurant.dishes.map((dish) => (
          <div className="dish-candidate" key={dish.id}>
            <span className="dish-candidate-name">{dish.name}</span>
            <span className="dish-candidate-meta">
              <span>₹{dish.price}</span>
              <span>★ {dish.rating.toFixed(1)}</span>
              <span
                className={`diet-chip${dish.veg_type === "egg" ? " is-egg" : ""}${dish.veg_type === "nonveg" ? " is-nonveg" : ""}`}
              >
                {dish.veg_type === "veg"
                  ? "Veg"
                  : dish.veg_type === "egg"
                    ? "Egg"
                    : "Non-veg"}
              </span>
            </span>
          </div>
        ))}
      </div>
    </article>
  );
}

function FoodArtwork({
  dishName,
  cuisine,
}: {
  dishName: string;
  cuisine: string;
}) {
  const image = foodArtSource(dishName, cuisine);
  return <Image src={image} alt="" width={100} height={100} />;
}

function foodArtSource(dishName: string, cuisine: string) {
  const subject = `${dishName} ${cuisine}`.toLocaleLowerCase();
  if (/\b(pizza|italian)\b/.test(subject)) return "/food/pizza.png";
  if (/\b(sushi|japanese)\b/.test(subject)) return "/food/sushi.png";
  if (/\b(taco|mexican)\b/.test(subject)) return "/food/taco.png";
  if (/\b(burger|hamburger|american)\b/.test(subject)) return "/food/hamburger.png";
  if (/\b(dumpling|momo|chinese|thai|korean|asian)\b/.test(subject)) {
    return "/food/dumpling.png";
  }
  if (/\b(indian|curry|rice|biryani|masala|paneer|dal|dosa|thali)\b/.test(subject)) {
    return "/food/curry-rice.png";
  }
  return "/food/bento-box.png";
}

function parseSearchResults(value: unknown): SearchRestaurant[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((candidate): SearchRestaurant[] => {
    if (
      !isRecord(candidate) ||
      typeof candidate.id !== "string" ||
      typeof candidate.name !== "string" ||
      typeof candidate.city !== "string" ||
      typeof candidate.cuisine !== "string" ||
      typeof candidate.rating !== "number" ||
      typeof candidate.is_open !== "boolean" ||
      typeof candidate.estimated_delivery_minutes !== "number"
    ) {
      return [];
    }

    return [
      {
        id: candidate.id,
        name: candidate.name,
        city: candidate.city,
        cuisine: candidate.cuisine,
        rating: candidate.rating,
        is_open: candidate.is_open,
        estimated_delivery_minutes: candidate.estimated_delivery_minutes,
        dishes: Array.isArray(candidate.dishes)
          ? candidate.dishes.filter(isSearchDish)
          : [],
      },
    ];
  });
}

function isSearchDish(value: unknown): value is SearchDish {
  return (
    isRecord(value) &&
    typeof value.id === "string" &&
    typeof value.name === "string" &&
    (value.veg_type === "veg" ||
      value.veg_type === "egg" ||
      value.veg_type === "nonveg") &&
    typeof value.price === "number" &&
    typeof value.rating === "number"
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function canCancel(status: string) {
  return ["PLACED", "ACCEPTED", "PREPARING"].includes(status);
}

function splitAllergens(value: string) {
  return value
    .split(",")
    .map((item) => item.trim().toLocaleLowerCase())
    .filter(Boolean);
}

function parseOptionalNumber(value: FormDataEntryValue | null): number | null {
  if (value === null || String(value).trim() === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}
