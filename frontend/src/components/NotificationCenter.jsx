import React, { createContext, useContext, useState, useEffect, useRef, useCallback } from "react";
import { useNavigate } from "react-router-dom";
import {
  Bell, BellRing, BellOff, CheckCheck, Volume2, VolumeX,
  MessageCircle, Sparkles, UserPlus, Calendar, AlertTriangle, ExternalLink, Send,
  PauseCircle, PlayCircle,
} from "lucide-react";
import { toast } from "sonner";
import api from "@/lib/api";
import { cn } from "@/lib/utils";
import { relative } from "@/lib/format";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";

const NotificationContext = createContext(null);

function urlBase64ToUint8Array(base64String) {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const rawData = window.atob(base64);
  const outputArray = new Uint8Array(rawData.length);
  for (let i = 0; i < rawData.length; ++i) {
    outputArray[i] = rawData.charCodeAt(i);
  }
  return outputArray;
}

function playNotificationChime() {
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;

    const playTone = (freq, startOffset, duration) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, now + startOffset);
      gain.gain.setValueAtTime(0.001, now + startOffset);
      gain.gain.exponentialRampToValueAtTime(0.14, now + startOffset + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.001, now + startOffset + duration);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + startOffset);
      osc.stop(now + startOffset + duration);
    };

    playTone(880, 0, 0.14);
    playTone(1174.66, 0.11, 0.22);
    setTimeout(() => {
      ctx.close().catch(() => {});
    }, 600);
  } catch {
    // Browser autoplay policies can block sound before user gesture; ignore gracefully
  }
}

function showBrowserNativeNotification(item, onNavigate) {
  if (typeof window === "undefined" || !("Notification" in window)) return;
  if (window.Notification.permission !== "granted") return;

  const targetUrl = item.link || "/whatsapp";
  const opts = {
    body: item.message,
    icon: "/images/ParshAgent_icon_only.png",
    badge: "/images/ParshAgent_icon_only.png",
    tag: `parshagent-notif-${item.id}`,
    renotify: true,
  };

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.ready
      .then((reg) => reg.showNotification(item.title, { ...opts, data: { url: targetUrl } }))
      .catch(() => {
        try {
          const n = new window.Notification(item.title, opts);
          n.onclick = () => {
            window.focus();
            onNavigate(targetUrl);
          };
        } catch {
          // ignore
        }
      });
  } else {
    try {
      const n = new window.Notification(item.title, opts);
      n.onclick = () => {
        window.focus();
        onNavigate(targetUrl);
      };
    } catch {
      // ignore
    }
  }
}

export function NotificationProvider({ children }) {
  const nav = useNavigate();
  const [items, setItems] = useState([]);
  const [soundEnabled, setSoundEnabled] = useState(() => {
    const saved = localStorage.getItem("parshagent_notif_sound");
    return saved !== "false";
  });
  const [permission, setPermission] = useState(() =>
    typeof window !== "undefined" && "Notification" in window
      ? window.Notification.permission
      : "unsupported"
  );
  const [pushSubscribed, setPushSubscribed] = useState(false);
  const [subscribing, setSubscribing] = useState(false);
  const [testing, setTesting] = useState(false);
  const [alertsPaused, setAlertsPaused] = useState(false);
  const [togglingAlerts, setTogglingAlerts] = useState(false);

  const initialLoadDoneRef = useRef(false);
  const maxSeenIdRef = useRef(0);

  const fetchAlertsStatus = useCallback(async () => {
    try {
      const { data } = await api.get("/notifications/alerts-status");
      setAlertsPaused(Boolean(data?.paused));
    } catch {
      // ignore
    }
  }, []);

  const toggleAlertsPaused = async () => {
    const next = !alertsPaused;
    setTogglingAlerts(true);
    try {
      const { data } = await api.post("/notifications/alerts-status", { paused: next });
      setAlertsPaused(Boolean(data?.paused));
      toast.success(next ? "Auto Emails & Alerts Paused (Broadcast Safe Mode)" : "Auto Emails & Alerts Resumed!");
    } catch {
      toast.error("Failed to update auto-alerts state");
    } finally {
      setTogglingAlerts(false);
    }
  };

  const toggleSound = () => {
    const next = !soundEnabled;
    setSoundEnabled(next);
    localStorage.setItem("parshagent_notif_sound", String(next));
  };

  const syncPushSubscription = useCallback(async (requestPerm = false) => {
    if (typeof window === "undefined" || !("Notification" in window)) {
      if (requestPerm) toast.error("Browser does not support notifications.");
      return false;
    }

    setSubscribing(true);
    try {
      let perm = window.Notification.permission;
      if (requestPerm && perm !== "granted") {
        perm = await window.Notification.requestPermission();
        setPermission(perm);
      }

      if (perm !== "granted") {
        if (requestPerm) {
          toast.error(
            perm === "denied"
              ? "Notifications are blocked in browser settings. Please allow notifications for parshagent.com."
              : "Notification permission was dismissed."
          );
        }
        return false;
      }

      if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
        if (requestPerm) {
          toast.success("Browser notifications enabled! (Install PWA for background mobile push)");
        }
        return true;
      }

      const reg = await navigator.serviceWorker.ready;
      const { data } = await api.get("/notifications/vapid-public-key");
      const pubKey = data?.public_key;
      if (!pubKey) return false;

      let sub = await reg.pushManager.getSubscription();
      if (!sub) {
        sub = await reg.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: urlBase64ToUint8Array(pubKey),
        });
      }

      const subJson = sub.toJSON();
      if (subJson?.endpoint && subJson?.keys?.p256dh && subJson?.keys?.auth) {
        await api.post("/notifications/subscribe", {
          endpoint: subJson.endpoint,
          keys: {
            p256dh: subJson.keys.p256dh,
            auth: subJson.keys.auth,
          },
        });
        setPushSubscribed(true);
        if (requestPerm) {
          toast.success("Phone & Browser Push Alerts enabled!");
        }
        return true;
      }
      return false;
    } catch (err) {
      if (requestPerm) {
        toast.error("Could not activate push alerts: " + (err?.message || "Check browser settings"));
      }
      return false;
    } finally {
      setSubscribing(false);
    }
  }, []);

  const fetchNotifications = useCallback(async () => {
    try {
      const { data } = await api.get("/notifications");
      const list = Array.isArray(data) ? data : [];
      setItems(list);

      const newestId = list.length > 0 ? Math.max(...list.map((n) => n.id)) : 0;

      if (!initialLoadDoneRef.current) {
        initialLoadDoneRef.current = true;
        maxSeenIdRef.current = newestId;
        return;
      }

      const freshUnread = list.filter((n) => !n.is_read && n.id > maxSeenIdRef.current);
      if (newestId > maxSeenIdRef.current) {
        maxSeenIdRef.current = newestId;
      }

      if (freshUnread.length > 0) {
        if (soundEnabled) {
          playNotificationChime();
        }
        const latest = freshUnread[0];
        const targetLink = latest.link || "/whatsapp";

        toast(latest.title, {
          description: latest.message,
          action: {
            label: "Open",
            onClick: () => nav(targetLink),
          },
        });

        // Show native OS notification when browser tab is backgrounded OR permission is granted
        if (document.hidden || window.Notification?.permission === "granted") {
          showBrowserNativeNotification(latest, nav);
        }
      }
    } catch {
      // ignore transient polling errors
    }
  }, [nav, soundEnabled]);

  useEffect(() => {
    fetchNotifications();
    fetchAlertsStatus();
    const timer = setInterval(fetchNotifications, 10000);
    const onFocus = () => fetchNotifications();
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onFocus);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onFocus);
    };
  }, [fetchNotifications, fetchAlertsStatus]);

  // Auto-heal push subscription silently when permission was already granted
  useEffect(() => {
    if (permission === "granted") {
      syncPushSubscription(false);
    }
  }, [permission, syncPushSubscription]);

  const markRead = async (item) => {
    const target = item.link || "/whatsapp";
    if (!item.is_read) {
      setItems((prev) => prev.map((x) => (x.id === item.id ? { ...x, is_read: true } : x)));
      api.post(`/notifications/${item.id}/read`).catch(() => {});
    }
    nav(target);
  };

  const markAllRead = async () => {
    setItems((prev) => prev.map((x) => ({ ...x, is_read: true })));
    try {
      await api.post("/notifications/read-all");
    } catch {
      // ignore
    }
  };

  const sendTestAlert = async () => {
    setTesting(true);
    try {
      if (permission !== "granted") {
        await syncPushSubscription(true);
      }
      await api.post("/notifications/test");
      await fetchNotifications();
      if (soundEnabled) playNotificationChime();
      toast.success("Test notification dispatched!");
    } catch {
      toast.error("Failed to send test alert");
    } finally {
      setTesting(false);
    }
  };

  const unreadCount = items.filter((n) => !n.is_read).length;

  return (
    <NotificationContext.Provider
      value={{
        items,
        unreadCount,
        soundEnabled,
        toggleSound,
        permission,
        pushSubscribed,
        subscribing,
        testing,
        syncPushSubscription,
        markRead,
        markAllRead,
        sendTestAlert,
        fetchNotifications,
        alertsPaused,
        togglingAlerts,
        toggleAlertsPaused,
      }}
    >
      {children}
    </NotificationContext.Provider>
  );
}

function getCategoryIcon(cat) {
  switch (cat) {
    case "new_lead":
      return <UserPlus className="w-4 h-4 text-emerald-500 shrink-0" />;
    case "discovery_call":
      return <Calendar className="w-4 h-4 text-indigo-500 shrink-0" />;
    case "handover_requested":
      return <AlertTriangle className="w-4 h-4 text-rose-500 shrink-0" />;
    case "summary":
      return <Sparkles className="w-4 h-4 text-amber-500 shrink-0" />;
    case "whatsapp":
    default:
      return <MessageCircle className="w-4 h-4 text-emerald-500 shrink-0" />;
  }
}

export function NotificationBell({ isDark }) {
  const ctx = useContext(NotificationContext);
  const [open, setOpen] = useState(false);

  if (!ctx) return null;

  const {
    items,
    unreadCount,
    soundEnabled,
    toggleSound,
    permission,
    pushSubscribed,
    subscribing,
    testing,
    syncPushSubscription,
    markRead,
    markAllRead,
    sendTestAlert,
    alertsPaused,
    togglingAlerts,
    toggleAlertsPaused,
  } = ctx;

  const needsPushEnable = permission !== "granted" || !pushSubscribed;

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label="Notifications"
          data-testid="notification-bell-btn"
          className={cn(
            "relative p-2 rounded-full transition-colors cursor-pointer",
            isDark
              ? "hover:bg-white/10 text-slate-300 hover:text-white"
              : "hover:bg-indigo-50 text-slate-600 hover:text-indigo-700"
          )}
        >
          {unreadCount > 0 ? (
            <BellRing className="h-4.5 w-4.5 text-emerald-500 animate-pulse" />
          ) : (
            <Bell className="h-4.5 w-4.5" />
          )}
          {unreadCount > 0 && (
            <span className="absolute -top-0.5 -right-0.5 min-w-[17px] h-[17px] px-1 rounded-full bg-rose-500 text-white text-[10px] font-bold flex items-center justify-center shadow-xs">
              {unreadCount > 99 ? "99+" : unreadCount}
            </span>
          )}
        </button>
      </PopoverTrigger>

      <PopoverContent
        align="end"
        sideOffset={8}
        className="w-[340px] sm:w-[390px] p-0 rounded-2xl border border-slate-200 dark:border-[#1E2D40] bg-white dark:bg-[#0F1926] shadow-2xl overflow-hidden z-50"
      >
        {/* Header */}
        <div className="px-4 py-3 border-b border-slate-100 dark:border-[#1E2D40] flex items-center justify-between gap-2 bg-slate-50/70 dark:bg-[#121D2C]">
          <div className="flex items-center gap-2">
            <span className="font-semibold text-sm text-slate-900 dark:text-[#F1F5F9]">
              Notifications
            </span>
            {unreadCount > 0 && (
              <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-rose-500/15 text-rose-600 dark:text-rose-400">
                {unreadCount} new
              </span>
            )}
          </div>
          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={toggleSound}
              title={soundEnabled ? "Mute chime sound" : "Unmute chime sound"}
              className="p-1.5 rounded-lg text-slate-500 dark:text-[#94A3B8] hover:bg-slate-200/70 dark:hover:bg-[#1C2A3D] hover:text-slate-900 dark:hover:text-[#F1F5F9]"
            >
              {soundEnabled ? <Volume2 className="w-3.5 h-3.5 text-emerald-500" /> : <VolumeX className="w-3.5 h-3.5" />}
            </button>
            <button
              type="button"
              onClick={sendTestAlert}
              disabled={testing}
              title="Send test alert"
              className="px-2 py-1 rounded-lg text-[11px] font-medium text-indigo-600 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-[#1C2A3D] flex items-center gap-1"
            >
              <Send className="w-3 h-3" />
              {testing ? "..." : "Test"}
            </button>
            {unreadCount > 0 && (
              <button
                type="button"
                onClick={markAllRead}
                title="Mark all as read"
                className="p-1.5 rounded-lg text-slate-500 dark:text-[#94A3B8] hover:bg-slate-200/70 dark:hover:bg-[#1C2A3D] hover:text-slate-900 dark:hover:text-[#F1F5F9]"
              >
                <CheckCheck className="w-4 h-4" />
              </button>
            )}
          </div>
        </div>

        {/* Auto Emails & Founder Alerts Pause / Resume Bar */}
        <div
          className={cn(
            "px-3.5 py-2 border-b border-slate-100 dark:border-[#1E2D40] flex items-center justify-between gap-2 text-[11px]",
            alertsPaused
              ? "bg-amber-50/90 dark:bg-[#291E0D] text-amber-800 dark:text-[#FBBF24]"
              : "bg-slate-50/70 dark:bg-[#121D2C] text-slate-600 dark:text-[#94A3B8]"
          )}
        >
          <div className="flex items-center gap-1.5 font-medium truncate">
            {alertsPaused ? (
              <>
                <PauseCircle className="w-3.5 h-3.5 shrink-0 text-amber-500" />
                <span>Auto Emails &amp; Push Paused</span>
              </>
            ) : (
              <>
                <PlayCircle className="w-3.5 h-3.5 shrink-0 text-emerald-500" />
                <span>Auto Emails &amp; Push Active</span>
              </>
            )}
          </div>
          <button
            type="button"
            disabled={togglingAlerts}
            onClick={toggleAlertsPaused}
            className={cn(
              "px-2.5 py-1 rounded-lg font-semibold text-[10px] shrink-0 transition-colors cursor-pointer",
              alertsPaused
                ? "bg-emerald-600 hover:bg-emerald-700 text-white"
                : "bg-amber-500/15 hover:bg-amber-500/25 text-amber-700 dark:text-[#FBBF24] border border-amber-500/30"
            )}
          >
            {togglingAlerts ? "..." : alertsPaused ? "Resume Alerts" : "Pause Alerts"}
          </button>
        </div>

        {/* PWA / Browser Push Permission Bar */}
        {permission !== "unsupported" && (
          <div className="px-3.5 py-2.5 border-b border-slate-100 dark:border-[#1E2D40] bg-indigo-50/60 dark:bg-[#152233] flex items-center justify-between gap-2">
            {permission === "granted" && pushSubscribed ? (
              <div className="flex items-center gap-2 text-[11px] text-emerald-700 dark:text-[#34D399] font-medium">
                <span className="w-2 h-2 rounded-full bg-emerald-500 animate-pulse" />
                <span>PWA &amp; Browser Push Alerts Active</span>
              </div>
            ) : permission === "denied" ? (
              <div className="flex items-center gap-2 text-[11px] text-rose-600 dark:text-[#FB7185]">
                <BellOff className="w-3.5 h-3.5 shrink-0" />
                <span>Blocked in browser settings — allow notifications for instant alerts.</span>
              </div>
            ) : (
              <>
                <div className="text-[11px] text-slate-700 dark:text-[#CBD5E1] leading-snug">
                  <span className="font-semibold block text-slate-900 dark:text-[#F1F5F9]">
                    Get alerts on your phone &amp; desktop
                  </span>
                  Ring when a new WhatsApp lead or message arrives.
                </div>
                <Button
                  size="sm"
                  disabled={subscribing}
                  onClick={() => syncPushSubscription(true)}
                  className="h-7 px-2.5 text-[11px] bg-emerald-600 hover:bg-emerald-700 text-white rounded-lg shrink-0"
                >
                  {subscribing ? "Enabling..." : "Enable"}
                </Button>
              </>
            )}
          </div>
        )}

        {/* Notification List */}
        <div className="max-h-[360px] overflow-y-auto divide-y divide-slate-100 dark:divide-[#1A2636]">
          {items.length === 0 ? (
            <div className="py-10 px-6 text-center text-xs text-slate-500 dark:text-[#94A3B8]">
              <Bell className="w-8 h-8 mx-auto mb-2 opacity-40" />
              <p className="font-medium text-slate-700 dark:text-[#CBD5E1]">No notifications yet</p>
              <p className="mt-1">New WhatsApp leads, messages, meetings, and AI chat summaries will appear here.</p>
            </div>
          ) : (
            items.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => {
                  setOpen(false);
                  markRead(item);
                }}
                className={cn(
                  "w-full text-left px-3.5 py-3 transition-colors flex items-start gap-2.5",
                  !item.is_read
                    ? "bg-emerald-50/50 dark:bg-[#18273A] hover:bg-emerald-50 dark:hover:bg-[#1C2A3D]"
                    : "hover:bg-slate-50 dark:hover:bg-[#152233]"
                )}
              >
                <div className="mt-0.5 p-1.5 rounded-lg bg-slate-100 dark:bg-[#121D2C] border border-slate-200/70 dark:border-[#1E2D40]">
                  {getCategoryIcon(item.category)}
                </div>
                <div className="min-w-0 flex-1">
                  <div className="flex items-start justify-between gap-2">
                    <span
                      className={cn(
                        "text-xs leading-snug line-clamp-1",
                        !item.is_read
                          ? "font-semibold text-slate-900 dark:text-[#F1F5F9]"
                          : "font-medium text-slate-700 dark:text-[#CBD5E1]"
                      )}
                    >
                      {item.title}
                    </span>
                    {!item.is_read && (
                      <span className="w-2 h-2 rounded-full bg-emerald-500 shrink-0 mt-1" />
                    )}
                  </div>
                  <p className="text-[11px] text-slate-600 dark:text-[#94A3B8] mt-0.5 line-clamp-2 leading-relaxed">
                    {item.message}
                  </p>
                  <div className="flex items-center justify-between mt-1.5 text-[10px] text-slate-400 dark:text-[#627588]">
                    <span>{relative(item.created_at)}</span>
                    <span className="inline-flex items-center gap-0.5 text-emerald-600 dark:text-[#34D399] font-medium">
                      Open <ExternalLink className="w-2.5 h-2.5" />
                    </span>
                  </div>
                </div>
              </button>
            ))
          )}
        </div>

        {/* Footer nudge when push is still off */}
        {needsPushEnable && permission === "default" && (
          <div className="px-3.5 py-2 bg-slate-50 dark:bg-[#121D2C] border-t border-slate-100 dark:border-[#1E2D40] text-[10px] text-slate-500 dark:text-[#94A3B8] text-center">
            Tip: Click <strong>Enable</strong> above to get background lock-screen alerts on mobile PWA.
          </div>
        )}
      </PopoverContent>
    </Popover>
  );
}
