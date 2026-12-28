import { useState } from "react";
import { api, type Profile } from "./api";
import { X } from "lucide-react";

export default function Account({
  mode,
  set,
  profile,
  email,
}: {
  mode: string;
  set: (x: string) => void;
  profile: Profile;
  email?: string;
}) {
  const [error, fail] = useState("");
  const [busy, setBusy] = useState(false);
  const [locating, setLocating] = useState(false);
  const [locationMessage, setLocationMessage] = useState("");
  const [coordinates, setCoordinates] = useState(
    profile.lat != null && profile.lng != null
      ? { lat: profile.lat, lng: profile.lng }
      : null,
  );
  const edit = mode === "Profile",
    login = mode === "Sign in";

  function useCurrentLocation() {
    if (!window.isSecureContext || !navigator.geolocation) {
      setLocationMessage(
        "Current location needs HTTPS or localhost. You can use the city centre estimate.",
      );
      return;
    }
    setLocating(true);
    setLocationMessage("");
    navigator.geolocation.getCurrentPosition(
      ({ coords }) => {
        setCoordinates({ lat: coords.latitude, lng: coords.longitude });
        setLocationMessage(
          "Location found. Save your profile to use it for delivery estimates.",
        );
        setLocating(false);
      },
      ({ code }) => {
        setLocationMessage(
          code === 1
            ? "Location permission wasn’t granted. You can use the city centre estimate."
            : "Current location couldn’t be found. Try again or use the city centre estimate.",
        );
        setLocating(false);
      },
      { timeout: 10000, maximumAge: 0 },
    );
  }

  function clearCoordinates() {
    setCoordinates(null);
    setLocationMessage("");
  }

  return (
    <div className={edit ? "shade" : "auth-form"}>
      <form
        className="account"
        role={edit ? "dialog" : undefined}
        aria-label={mode}
        onSubmit={async (e) => {
          e.preventDefault();
          if (busy || locating) return;
          setBusy(true);
          fail("");
          const fd = new FormData(e.currentTarget);
          const obj = Object.fromEntries(fd);
          const details = {
            city: obj.city,
            address: String(obj.address ?? "").trim() || null,
            diet: obj.diet,
            allergens: fd.getAll("allergy"),
            ...(edit
              ? {
                  lat: coordinates?.lat ?? null,
                  lng: coordinates?.lng ?? null,
                }
              : {}),
          };
          try {
            if (edit) await api("profile", details, "PUT");
            else {
              const r = await api(login ? "login" : "register", {
                email: obj.email,
                password: obj.password,
                ...(!login ? { profile: details } : {}),
              });
              sessionStorage.setItem("token", r.token);
              sessionStorage.removeItem("demo");
            }
            location.reload();
          } catch (err) {
            fail((err as Error).message);
            setBusy(false);
          }
        }}
      >
        <div className="between">
          <h2>{mode}</h2>
          {edit && (
            <button type="button" aria-label="Close" onClick={() => set("")}>
              <X />
            </button>
          )}
        </div>
        {edit && email && <small>Signed in as {email}</small>}
        {!edit && (
          <>
            <label>
              Email
              <input name="email" type="email" autoComplete="email" required />
            </label>
            <label>
              Password
              <input
                type="password"
                minLength={8}
                name="password"
                autoComplete={login ? "current-password" : "new-password"}
                required
                placeholder="At least 8 characters"
              />
            </label>
          </>
        )}
        {!login && (
          <>
            <label>
              Delivery city
              <select
                name="city"
                defaultValue={profile.city}
                onChange={clearCoordinates}
                disabled={locating}
              >
                {[
                  "Bengaluru",
                  "Mumbai",
                  "Delhi",
                  "Pune",
                  "Chennai",
                  "Hyderabad",
                ].map((x) => (
                  <option key={x}>{x}</option>
                ))}
              </select>
            </label>
            <label>
              Delivery address (optional)
              <input
                name="address"
                minLength={2}
                maxLength={300}
                defaultValue={edit ? (profile.address ?? "") : ""}
                onChange={clearCoordinates}
                disabled={locating}
              />
            </label>
            {edit && (
              <div>
                <div className="flex flex-wrap gap-3">
                  <button
                    type="button"
                    className="link"
                    onClick={useCurrentLocation}
                    disabled={locating || busy}
                  >
                    {locating ? "Finding location…" : "Use current location"}
                  </button>
                  {coordinates && (
                    <button
                      type="button"
                      className="link"
                      onClick={clearCoordinates}
                      disabled={locating || busy}
                    >
                      Use city centre instead
                    </button>
                  )}
                </div>
                <small role="status">
                  {locationMessage ||
                    (coordinates
                      ? "Using your saved location for delivery estimates."
                      : "Delivery estimates use the city centre. Use your current location only if you’re at your delivery address.")}
                </small>
              </div>
            )}
            <label>
              Diet
              <select name="diet" defaultValue={profile.diet}>
                {["veg", "nonveg", "jain", "eggetarian"].map((x) => (
                  <option key={x}>{x}</option>
                ))}
              </select>
            </label>
            <fieldset>
              <legend>Allergens</legend>
              {[
                "peanut",
                "tree_nut",
                "soy",
                "dairy",
                "gluten",
                "egg",
                "shellfish",
              ].map((x) => (
                <label className="check" key={x}>
                  <input
                    type="checkbox"
                    name="allergy"
                    value={x}
                    defaultChecked={profile.allergens.includes(x)}
                  />
                  {x.replace("_", " ")}
                </label>
              ))}
            </fieldset>
            {edit && (
              <small className="warning">
                Saving clears your cart and pending approvals.
              </small>
            )}
          </>
        )}
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <button className="primary" disabled={busy || locating}>
          {edit ? "Save profile" : mode}
        </button>
        {login && (
          <button
            type="button"
            className="link"
            disabled={busy}
            onClick={() => set("Forgot password")}
          >
            Forgot password?
          </button>
        )}
        {!edit && (
          <button
            type="button"
            className="link"
            onClick={() => {
              fail("");
              set(login ? "Create account" : "Sign in");
            }}
          >
            {login ? "Create account" : "Sign in"}
          </button>
        )}
        {edit && (
          <button
            type="button"
            className="link"
            onClick={() => {
              sessionStorage.clear();
              location.reload();
            }}
          >
            Sign out
          </button>
        )}
      </form>
    </div>
  );
}
