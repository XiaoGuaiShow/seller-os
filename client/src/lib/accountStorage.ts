// Scope business content after /auth/me. Display names and email addresses are mutable.
// Never use browser state as an authorization check. The server verifies each request.
const CHANGE = "seller-os.auth.changed";
let prefix: string | undefined;
let personal = false;

export function personalWorkspace() {
  return personal && prefix !== undefined;
}

export function bindAccount(user: { role: "admin" | "user"; account_id?: string; personal_workspace?: boolean }) {
  personal = !!user.personal_workspace;
  prefix = user.role === "admin" && user.account_id === "admin" ? ""
    : user.role === "user" && /^[1-9][0-9]*$/.test(user.account_id ?? "")
      ? `seller-os.account.${user.account_id}:` : undefined;
}

export function canImportLegacy() {
  return prefix === "";
}

function scoped(area: "localStorage" | "sessionStorage") {
  return {
    getItem(key: string) {
      return prefix === undefined ? null : window[area].getItem(prefix + key);
    },
    setItem(key: string, value: string) {
      if (prefix !== undefined) window[area].setItem(prefix + key, value);
    },
    removeItem(key: string) {
      if (prefix !== undefined) window[area].removeItem(prefix + key);
    },
  };
}

export const accountLocal = scoped("localStorage");
export const accountSession = scoped("sessionStorage");

export function notifyAccountChange() {
  prefix = undefined;
  try { localStorage.setItem(CHANGE, crypto.randomUUID()); } catch { /* storage may be disabled */ }
}

export function watchAccountChanges() {
  const leave = () => {
    prefix = undefined;
    window.location.replace("/");
  };
  const onStorage = (event: StorageEvent) => {
    if (event.key === CHANGE) leave();
  };
  const onShow = (event: PageTransitionEvent) => {
    if (event.persisted) leave();
  };
  window.addEventListener("storage", onStorage);
  window.addEventListener("pageshow", onShow);
  return () => {
    prefix = undefined;
    window.removeEventListener("storage", onStorage);
    window.removeEventListener("pageshow", onShow);
  };
}
