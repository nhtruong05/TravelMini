import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import "../css/profile.css";

const API_BASE = import.meta.env.VITE_API_BASE_URL || "";
const PROFILE_PATH = "/api/auth/me";

const TRANSPORTS = {
  all: { label: "Tất cả phương tiện", shortLabel: "Tất cả", icon: "▤", color: "blue" },
  bus: { label: "Xe khách", shortLabel: "Xe khách", icon: "▰", color: "blue" },
  flight: { label: "Máy bay", shortLabel: "Máy bay", icon: "✈", color: "sky" },
  train: { label: "Tàu hỏa", shortLabel: "Tàu hỏa", icon: "▥", color: "green" },
};

function initials(name = "") {
  const parts = String(name).trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "TM";
  return parts.slice(-2).map((part) => part[0]?.toUpperCase() || "").join("");
}

function pickUser(payload) {
  const candidate = payload?.user || payload?.data?.user || payload?.profile || payload?.data?.profile || payload?.data || payload;
  if (!candidate || typeof candidate !== "object" || Array.isArray(candidate)) return null;
  return {
    ...candidate,
    name: candidate.name || candidate.full_name || candidate.fullName || candidate.username || "Người dùng Travel Mini",
    email: candidate.email || candidate.email_address || "",
    phone: candidate.phone || candidate.phone_number || candidate.phoneNumber || "",
    role: candidate.role || candidate.accountType || "CUSTOMER",
    createdAt: candidate.createdAt || candidate.created_at || candidate.createdDate || null,
  };
}

async function requestJson(path, options = {}) {
  const token = sessionStorage.getItem("access_token");
  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: {
      Accept: "application/json",
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(options.headers || {}),
    },
  });
  const contentType = response.headers.get("content-type") || "";
  const payload = contentType.includes("application/json") ? await response.json().catch(() => null) : null;
  if (!response.ok || payload?.success === false) {
    const error = new Error(payload?.message || payload?.msg || payload?.error || `Yêu cầu thất bại (HTTP ${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return payload;
}

function extractItems(payload) {
  const value = payload?.items ?? payload?.bookings ?? payload?.data?.items ?? payload?.data?.bookings ?? payload?.data;
  return Array.isArray(value) ? value : [];
}

function normaliseBooking(item) {
  const booking = item || {};
  const rawTransport = String(booking.transport || booking.type || booking.orderType || "bus").toLowerCase();
  const transport = rawTransport.includes("flight") || rawTransport.includes("plane") ? "flight" : rawTransport.includes("train") || rawTransport.includes("rail") ? "train" : "bus";
  const trip = booking.trip || booking.flight || booking.train || booking.journey || {};
  const origin = booking.originName || booking.origin || booking.fromStation || booking.departureStation || trip.originName || trip.origin || trip.fromStation || trip.departureStation || "Điểm đi";
  const destination = booking.destinationName || booking.destination || booking.toStation || booking.arrivalStation || trip.destinationName || trip.destination || trip.toStation || trip.arrivalStation || "Điểm đến";
  const departure = booking.departureAt || booking.departureTime || booking.departureDate || booking.travelDate || trip.departureAt || trip.departureTime || trip.departureDate || null;
  const code = booking.bookingCode || booking.booking_code || booking.code || booking.reference || booking.id || booking._id || "—";
  const paymentStatus = String(booking.paymentStatus || "").toUpperCase();
  const bookingStatus = String(booking.status || booking.bookingStatus || "PENDING").toUpperCase();
  const status = paymentStatus.startsWith("PAID") ? paymentStatus : bookingStatus;
  const amount = booking.finalAmount ?? booking.totalAmount ?? booking.totalPrice ?? booking.amount ?? booking.total ?? booking.price ?? 0;
  return { ...booking, __transport: transport, __trip: trip, __origin: origin, __destination: destination, __departure: departure, __code: String(code), __status: status, __amount: amount };
}

function statusInfo(value) {
  const status = String(value || "PENDING").toUpperCase();
  if (status.startsWith("PAID")) return ["Đã thanh toán", "success"];
  const map = {
    ISSUED: ["Đã phát hành vé", "success"], SUCCESS: ["Thành công", "success"], CONFIRMED: ["Đã xác nhận", "success"], COMPLETED: ["Hoàn thành", "success"],
    PENDING: ["Đang chờ", "pending"], PENDING_PAYMENT: ["Chờ thanh toán", "pending"], PROCESSING: ["Đang xử lý", "pending"],
    PAYMENT_FAILED: ["Thanh toán thất bại", "danger"], FAILED: ["Thất bại", "danger"], CANCELLED: ["Đã hủy", "muted"], CANCELED: ["Đã hủy", "muted"], EXPIRED: ["Hết hạn", "muted"], REFUNDED: ["Đã hoàn tiền", "info"], CANCELLATION_REQUESTED: ["Đang yêu cầu hủy", "pending"],
  };
  return map[status] || [String(value || "Chưa cập nhật"), "muted"];
}

function formatMoney(value) {
  return new Intl.NumberFormat("vi-VN", { style: "currency", currency: "VND", maximumFractionDigits: 0 }).format(Number(value) || 0);
}

function formatDateTime(value) {
  if (!value) return "Chưa cập nhật";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat("vi-VN", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }).format(date);
}

function memberSince(value) {
  if (!value) return "Thành viên Travel Mini";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Thành viên Travel Mini";
  return `Thành viên từ ${date.toLocaleDateString("vi-VN", { month: "long", year: "numeric" })}`;
}

function detailPath(booking) {
  const code = encodeURIComponent(booking.__code);
  if (booking.__transport === "bus") return `/bus/bookings/${code}`;
  if (booking.__transport === "flight") return `/flight/ticket/${code}`;
  return `/train/ticket/${code}`;
}

function Icon({ name }) {
  const icons = { overview: "▦", person: "♙", history: "◷", bus: "▰", plane: "✈", train: "▥", shield: "✓", logout: "↪", edit: "✎", calendar: "▦", mail: "✉", phone: "☎", arrow: "↗", chart: "▥" };
  return <span className="tm-profile-icon" aria-hidden="true">{icons[name] || "•"}</span>;
}

function BookingRow({ booking }) {
  const transport = TRANSPORTS[booking.__transport] || TRANSPORTS.bus;
  const [label, tone] = statusInfo(booking.__status);
  return (
    <tr>
      <td><span className={`tm-profile-table-transport ${transport.color}`}><span>{transport.icon}</span>{transport.shortLabel}</span></td>
      <td><b className="tm-profile-table-code">{booking.__code}</b><small className="tm-profile-table-route">{booking.__origin} → {booking.__destination}</small></td>
      <td>{formatDateTime(booking.__departure)}</td>
      <td><span className={`tm-profile-status ${tone}`}><i />{label}</span></td>
      <td className="tm-profile-table-money">{formatMoney(booking.__amount)}</td>
      <td><Link className="tm-profile-table-action" to={detailPath(booking)} aria-label={`Xem booking ${booking.__code}`}>Chi tiết <span>→</span></Link></td>
    </tr>
  );
}

export default function Profile() {
  const navigate = useNavigate();
  const [user, setUser] = useState(null);
  const [form, setForm] = useState({ name: "", email: "", phone: "" });
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [saveMessage, setSaveMessage] = useState("");
  const [activeSection, setActiveSection] = useState("overview");
  const [editMode, setEditMode] = useState(false);
  const [historyItems, setHistoryItems] = useState([]);
  const [historyError, setHistoryError] = useState("");
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyLoaded, setHistoryLoaded] = useState(false);
  const [historyFilter, setHistoryFilter] = useState("all");
  const [historyQuery, setHistoryQuery] = useState("");

  const loadProfile = useCallback(async () => {
    const token = sessionStorage.getItem("access_token");
    if (!token) {
      setError("Bạn cần đăng nhập để xem hồ sơ cá nhân.");
      setUser(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError("");
    try {
      const payload = await requestJson(PROFILE_PATH, { method: "GET" });
      const normalized = pickUser(payload);
      if (!normalized) throw new Error("Dữ liệu hồ sơ từ máy chủ chưa đúng định dạng.");
      setUser(normalized);
      setForm({ name: normalized.name === "Người dùng Travel Mini" ? "" : normalized.name, email: normalized.email, phone: normalized.phone });
    } catch (err) {
      setError(err?.status === 401 ? "Phiên đăng nhập đã hết hạn. Hãy đăng nhập lại." : err?.message || "Không thể tải hồ sơ. Hãy kiểm tra Flask.");
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  const loadHistory = useCallback(async () => {
    if (!sessionStorage.getItem("access_token")) return;
    setHistoryLoading(true);
    setHistoryError("");
    try {
      const payload = await requestJson("/api/profile/history", { method: "GET" });
      const items = extractItems(payload).map(normaliseBooking);
      items.sort((a, b) => {
        const aDate = a.__departure ? new Date(a.__departure).getTime() : 0;
        const bDate = b.__departure ? new Date(b.__departure).getTime() : 0;
        return bDate - aDate;
      });
      setHistoryItems(items);
    } catch (err) {
      setHistoryItems([]);
      setHistoryError(err?.message || "Không tải được lịch sử đặt vé.");
    } finally {
      setHistoryLoaded(true);
      setHistoryLoading(false);
    }
  }, []);

  useEffect(() => { loadProfile(); }, [loadProfile]);
  useEffect(() => { if (user) loadHistory(); }, [user?.id, loadHistory]);

  const counts = useMemo(() => ({
    all: historyItems.length,
    bus: historyItems.filter((item) => item.__transport === "bus").length,
    flight: historyItems.filter((item) => item.__transport === "flight").length,
    train: historyItems.filter((item) => item.__transport === "train").length,
  }), [historyItems]);

  const spent = useMemo(() => historyItems.reduce((sum, item) => {
    const [label] = statusInfo(item.__status);
    return ["Đã thanh toán", "Đã phát hành vé", "Đã xác nhận", "Hoàn thành"].includes(label) ? sum + (Number(item.__amount) || 0) : sum;
  }, 0), [historyItems]);

  const filteredBookings = useMemo(() => {
    const query = historyQuery.trim().toLowerCase();
    return historyItems.filter((item) => {
      if (historyFilter !== "all" && item.__transport !== historyFilter) return false;
      if (activeSection === "bus" && item.__transport !== "bus") return false;
      if (activeSection === "flight" && item.__transport !== "flight") return false;
      if (activeSection === "train" && item.__transport !== "train") return false;
      if (!query) return true;
      return [item.__code, item.__origin, item.__destination, item.provider, item.airline, item.operator, item.flightNumber, item.trainCode].filter(Boolean).join(" ").toLowerCase().includes(query);
    });
  }, [historyItems, historyFilter, historyQuery, activeSection]);

  function openSection(section) {
    setActiveSection(section);
    setSaveMessage("");
    if (["bus", "flight", "train"].includes(section)) setHistoryFilter(section);
    else if (section === "history") setHistoryFilter("all");
    if (section !== "personal") setEditMode(false);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function handleLogout() {
    sessionStorage.removeItem("access_token");
    sessionStorage.removeItem("refresh_token");
    sessionStorage.removeItem("user");
    navigate("/login");
  }

  function setField(key, value) {
    setForm((current) => ({ ...current, [key]: value }));
    setSaveMessage("");
  }

  async function handleSave(event) {
    event.preventDefault();
    if (!user || saving) return;
    if (!form.name.trim()) { setSaveMessage("Vui lòng nhập họ và tên."); return; }
    if (!form.email.trim() || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(form.email.trim())) { setSaveMessage("Vui lòng nhập email hợp lệ."); return; }
    if (form.phone.trim() && !/^[+\d\s().-]{8,24}$/.test(form.phone.trim())) { setSaveMessage("Số điện thoại chưa hợp lệ."); return; }
    setSaving(true);
    setSaveMessage("");
    try {
      const payload = await requestJson(PROFILE_PATH, { method: "PATCH", body: JSON.stringify({ name: form.name.trim(), email: form.email.trim(), phone: form.phone.trim() }) });
      const updated = pickUser(payload);
      if (!updated) throw new Error("Máy chủ không trả về hồ sơ sau khi cập nhật.");
      setUser((current) => ({ ...current, ...updated }));
      setForm({ name: updated.name, email: updated.email, phone: updated.phone });
      setSaveMessage("Đã lưu thông tin cá nhân.");
      setEditMode(false);
      try {
        const stored = JSON.parse(sessionStorage.getItem("user") || "{}");
        sessionStorage.setItem("user", JSON.stringify({ ...stored, name: updated.name, email: updated.email, phone: updated.phone }));
      } catch { /* Session storage is a convenience cache only. */ }
      await loadHistory();
    } catch (err) {
      setSaveMessage(err?.status === 401 ? "Phiên đăng nhập đã hết hạn. Hãy đăng nhập lại." : err?.message || "Không lưu được thông tin. Vui lòng thử lại.");
    } finally {
      setSaving(false);
    }
  }

  const chartMax = Math.max(counts.bus, counts.flight, counts.train, 1);
  const latestBookings = historyItems.slice(0, 5);
  const sectionTitle = ({ overview: "Tổng quan tài khoản", personal: "Thông tin cá nhân", history: "Lịch sử đặt vé", bus: "Lịch sử vé xe khách", flight: "Lịch sử vé máy bay", train: "Lịch sử vé tàu hỏa" })[activeSection] || "Tổng quan tài khoản";

  return (
    <div className="tm-profile-page">
      <header className="tm-profile-header">
        <div className="tm-profile-header-inner">
          <Link className="tm-profile-brand" to="/" aria-label="Travel Mini trang chủ"><span className="tm-profile-brand-mark">✦</span><span>TRAVEL <b>MINI</b></span></Link>
          <nav className="tm-profile-topnav" aria-label="Điều hướng chính"><Link to="/">Trang chủ</Link><Link to="/bus/search">Vé xe khách</Link><Link to="/flight/search">Vé máy bay</Link><Link to="/train/search">Vé tàu hỏa</Link></nav>
          <div className="tm-profile-head-actions"><span className="tm-profile-secure"><Icon name="shield"/> Tài khoản an toàn</span><button type="button" className="tm-profile-logout" onClick={handleLogout}><Icon name="logout"/> Đăng xuất</button></div>
        </div>
      </header>

      <main className="tm-profile-main">
        <section className="tm-profile-welcome">
          <div className="tm-profile-welcome-copy">
            <div className="tm-profile-breadcrumb"><Link to="/">Trang chủ</Link><span>/</span><b>{sectionTitle}</b></div>
            <p className="tm-profile-eyebrow">KHÔNG GIAN CỦA BẠN</p>
            <h1>{activeSection === "overview" ? <>Xin chào{user?.name ? `, ${user.name}` : " bạn"}!</> : sectionTitle}</h1>
            <p className="tm-profile-lead">{activeSection === "overview" ? "Thông tin tài khoản và những hành trình của bạn được tổng hợp tại đây." : activeSection === "personal" ? "Xem thông tin đã lưu và chỉ bật chỉnh sửa khi bạn cần thay đổi." : "Theo dõi booking, tình trạng vé và thông tin hành trình trong một nơi."}</p>
            {user?.createdAt && <span className="tm-profile-member-since">{memberSince(user.createdAt)}</span>}
          </div>
          <div className="tm-profile-welcome-art" aria-hidden="true"><div className="tm-profile-art-sun"/><div className="tm-profile-art-cloud">✦</div><div className="tm-profile-art-ticket"><span>TRAVEL MINI</span><strong>Let's go!</strong><small>YOUR NEXT JOURNEY</small></div></div>
        </section>

        {error && <div className={`tm-profile-alert ${user ? "tm-profile-alert-info" : "tm-profile-alert-error"}`} role="alert"><span className="tm-profile-alert-symbol">!</span><div><strong>{user ? "Thông báo" : "Chưa tải được hồ sơ"}</strong><p>{error}</p></div>{!user && <Link className="tm-profile-alert-link" to="/login">Đăng nhập</Link>}</div>}

        <div className="tm-profile-layout">
          <aside className="tm-profile-sidebar">
            <div className="tm-profile-identity"><div className="tm-profile-avatar">{loading ? "…" : initials(user?.name)}</div><div className="tm-profile-identity-text"><strong>{loading ? "Đang tải hồ sơ…" : user?.name || "Khách Travel Mini"}</strong><span>{user?.email || "Tài khoản của bạn"}</span></div><span className="tm-profile-member-tag">{user ? "MEMBER" : "GUEST"}</span></div>
            <div className="tm-profile-nav-label">TÀI KHOẢN</div>
            <button type="button" className={`tm-profile-side-link ${activeSection === "overview" ? "is-active" : ""}`} onClick={() => openSection("overview")}><Icon name="overview"/><span>Tổng quan</span><b>›</b></button>
            <button type="button" className={`tm-profile-side-link ${activeSection === "personal" ? "is-active" : ""}`} onClick={() => openSection("personal")}><Icon name="person"/><span>Thông tin cá nhân</span><b>›</b></button>
            <button type="button" className={`tm-profile-side-link ${["history", "bus", "flight", "train"].includes(activeSection) ? "is-active" : ""}`} onClick={() => openSection("history")}><Icon name="history"/><span>Lịch sử đặt vé</span><b>›</b></button>
            <div className="tm-profile-nav-label tm-profile-nav-label-spaced">THEO PHƯƠNG TIỆN</div>
            {(["bus", "flight", "train"]).map((transport) => <button key={transport} type="button" className={`tm-profile-side-link ${activeSection === transport ? "is-active" : ""}`} onClick={() => openSection(transport)}><Icon name={transport === "bus" ? "bus" : transport === "flight" ? "plane" : "train"}/><span>{TRANSPORTS[transport].label}</span><em className="tm-profile-side-count">{counts[transport]}</em></button>)}
            <div className="tm-profile-sidebar-help"><div className="tm-profile-help-icon">✧</div><strong>Sẵn sàng cho chuyến đi mới?</strong><p>Khám phá thêm lựa chọn cho hành trình tiếp theo của bạn.</p><Link to="/">Khám phá ngay <span>→</span></Link></div>
          </aside>

          <div className="tm-profile-content">
            {activeSection === "overview" && <div className="tm-profile-section-stack">
              <section className="tm-profile-kpi-grid" aria-label="Thống kê booking">
                <div className="tm-profile-kpi-card"><span className="tm-profile-kpi-icon blue">▤</span><div><small>Tổng booking</small><strong>{counts.all}</strong><span>trên Travel Mini</span></div></div>
                <div className="tm-profile-kpi-card"><span className="tm-profile-kpi-icon green">✓</span><div><small>Đã xác nhận / thanh toán</small><strong>{historyItems.filter((item) => ["success", "info"].includes(statusInfo(item.__status)[1])).length}</strong><span>booking thành công</span></div></div>
                <div className="tm-profile-kpi-card"><span className="tm-profile-kpi-icon orange">₫</span><div><small>Tổng giá trị đã xác nhận</small><strong className="tm-profile-kpi-money">{formatMoney(spent)}</strong><span>từ booking đã thanh toán</span></div></div>
              </section>

              <section className="tm-profile-panel">
                <div className="tm-profile-panel-heading"><div><p className="tm-profile-eyebrow">THÔNG TIN ĐÃ LƯU</p><h2>Hồ sơ của bạn</h2><p>Đây là thông tin hiện được lưu trong tài khoản.</p></div><button type="button" className="tm-profile-primary-btn" onClick={() => { setForm({ name: user?.name === "Người dùng Travel Mini" ? "" : user?.name || "", email: user?.email || "", phone: user?.phone || "" }); setEditMode(false); openSection("personal"); }}>Xem thông tin <span>→</span></button></div>
                {loading ? <div className="tm-profile-loading"><span className="tm-profile-spinner"/> Đang tải hồ sơ…</div> : user ? <div className="tm-profile-overview-user">
                  <div className="tm-profile-overview-user-avatar">{initials(user.name)}</div>
                  <div className="tm-profile-overview-user-main"><span className="tm-profile-overview-name">{user.name}</span><span className="tm-profile-member-pill"><Icon name="shield"/> {String(user.role || "CUSTOMER").toUpperCase() === "CUSTOMER" ? "Khách hàng" : user.role}</span><p>Hồ sơ được đồng bộ từ tài khoản Travel Mini.</p></div>
                  <button type="button" className="tm-profile-secondary-btn" onClick={() => { setForm({ name: user.name, email: user.email, phone: user.phone }); setEditMode(false); openSection("personal"); }}>Sửa đổi thông tin <Icon name="arrow"/></button>
                  <div className="tm-profile-overview-fields"><div><span><Icon name="mail"/> Email</span><strong>{user.email || "Chưa cập nhật"}</strong></div><div><span><Icon name="phone"/> Số điện thoại</span><strong>{user.phone || "Chưa cập nhật"}</strong></div><div><span><Icon name="calendar"/> Ngày tham gia</span><strong>{user.createdAt ? new Date(user.createdAt).toLocaleDateString("vi-VN") : "—"}</strong></div></div>
                </div> : <div className="tm-profile-empty"><strong>Chưa có thông tin hồ sơ</strong><p>Đăng nhập lại để xem dữ liệu tài khoản.</p><Link to="/login" className="tm-profile-primary-btn">Đăng nhập</Link></div>}
              </section>

              <section className="tm-profile-panel">
                <div className="tm-profile-panel-heading"><div><p className="tm-profile-eyebrow">PHÂN TÍCH HÀNH TRÌNH</p><h2>Bạn đã đặt vé qua phương tiện nào?</h2><p>Thống kê số booking tìm được trong lịch sử tài khoản.</p></div><button className="tm-profile-text-btn" type="button" onClick={() => openSection("history")}>Xem lịch sử đầy đủ <span>→</span></button></div>
                {historyLoading ? <div className="tm-profile-loading"><span className="tm-profile-spinner"/> Đang tổng hợp lịch sử đặt vé…</div> : historyError ? <div className="tm-profile-history-warning"><strong>Chưa tải được thống kê</strong><p>{historyError}</p><button type="button" onClick={loadHistory}>Thử lại</button></div> : <div className="tm-profile-chart-layout">
                  <div className="tm-profile-chart-bars">{["bus", "flight", "train"].map((key) => <button className="tm-profile-chart-bar-row" key={key} type="button" onClick={() => openSection(key)}><span className={`tm-profile-chart-label ${TRANSPORTS[key].color}`}><i>{TRANSPORTS[key].icon}</i>{TRANSPORTS[key].label}</span><span className="tm-profile-chart-track"><i className={`tm-profile-chart-fill ${TRANSPORTS[key].color}`} style={{ width: `${counts[key] ? Math.max(8, (counts[key] / chartMax) * 100) : 0}%` }}/></span><strong>{counts[key]}</strong></button>)}</div>
                  <div className="tm-profile-chart-total"><span className="tm-profile-donut" style={{ "--bus": `${counts.all ? counts.bus / counts.all * 100 : 0}%`, "--flight": `${counts.all ? counts.flight / counts.all * 100 : 0}%` }}><b>{counts.all}</b><small>booking</small></span><p>Số lượt đặt vé được tổng hợp từ ba hệ thống.</p></div>
                </div>}
                <div className="tm-profile-transport-shortcuts">{["bus", "flight", "train"].map((key) => <button key={key} type="button" className="tm-profile-transport-shortcut" onClick={() => openSection(key)}><span className={`tm-profile-shortcut-icon ${TRANSPORTS[key].color}`}>{TRANSPORTS[key].icon}</span><span><b>{TRANSPORTS[key].label}</b><small>{counts[key]} booking</small></span><i>→</i></button>)}</div>
              </section>

              <section className="tm-profile-panel">
                <div className="tm-profile-panel-heading"><div><p className="tm-profile-eyebrow">CẬP NHẬT MỚI NHẤT</p><h2>Booking gần đây</h2><p>Năm booking gần nhất trong lịch sử của bạn.</p></div><button className="tm-profile-text-btn" type="button" onClick={() => openSection("history")}>Xem tất cả <span>→</span></button></div>
                {historyLoading ? <div className="tm-profile-loading"><span className="tm-profile-spinner"/> Đang tải booking…</div> : latestBookings.length ? <div className="tm-profile-table-wrap"><table className="tm-profile-table"><thead><tr><th>Phương tiện</th><th>Mã đặt chỗ / Hành trình</th><th>Khởi hành</th><th>Trạng thái</th><th>Tổng tiền</th><th/></tr></thead><tbody>{latestBookings.map((booking, index) => <BookingRow key={`${booking.__code}-${index}`} booking={booking}/>)}</tbody></table></div> : <div className="tm-profile-history-empty compact"><span>▤</span><strong>{historyLoaded ? "Chưa có booking" : "Lịch sử đặt vé"}</strong><p>{historyError || "Khi bạn đặt vé, thông tin sẽ xuất hiện tại đây."}</p><button type="button" onClick={() => openSection("history")}>Mở lịch sử đặt vé</button></div>}
              </section>
            </div>}

            {activeSection === "personal" && <section className="tm-profile-panel tm-profile-personal-panel">
              <div className="tm-profile-panel-heading"><div><p className="tm-profile-eyebrow">HỒ SƠ CỦA BẠN</p><h2>Thông tin cá nhân</h2><p>Xem các thông tin đang lưu; bấm sửa đổi nếu muốn cập nhật.</p></div>{!editMode && <button type="button" className="tm-profile-primary-btn" onClick={() => { setForm({ name: user?.name === "Người dùng Travel Mini" ? "" : user?.name || "", email: user?.email || "", phone: user?.phone || "" }); setSaveMessage(""); setEditMode(true); }}><Icon name="edit"/> Sửa đổi thông tin</button>}</div>
              {loading ? <div className="tm-profile-loading"><span className="tm-profile-spinner"/> Đang tải hồ sơ…</div> : !user ? <div className="tm-profile-empty"><strong>Đăng nhập để xem hồ sơ</strong><Link to="/login" className="tm-profile-primary-btn">Đăng nhập</Link></div> : !editMode ? <>
                <div className="tm-profile-personal-read"><div className="tm-profile-read-row"><span>Họ và tên</span><strong>{user.name || "Chưa cập nhật"}</strong></div><div className="tm-profile-read-row"><span>Email</span><strong>{user.email || "Chưa cập nhật"}</strong></div><div className="tm-profile-read-row"><span>Số điện thoại</span><strong>{user.phone || "Chưa cập nhật"}</strong></div><div className="tm-profile-read-row"><span>Loại tài khoản</span><strong>{user.role || "CUSTOMER"}</strong></div><div className="tm-profile-read-row"><span>Ngày tham gia</span><strong>{user.createdAt ? new Date(user.createdAt).toLocaleDateString("vi-VN") : "—"}</strong></div></div>
                <div className="tm-profile-panel-foot"><span className="tm-profile-foot-check">✓</span> Các thông tin trên là dữ liệu đã lưu. Chọn “Sửa đổi thông tin” để thay đổi.</div>
              </> : <form className="tm-profile-edit-form" onSubmit={handleSave}>
                <div className="tm-profile-form-grid"><label className="tm-profile-field"><span>Họ và tên <i>*</i></span><input type="text" value={form.name} onChange={(event) => setField("name", event.target.value)} autoComplete="name" maxLength={100} required/></label><label className="tm-profile-field"><span>Email <i>*</i></span><input type="email" value={form.email} onChange={(event) => setField("email", event.target.value)} autoComplete="email" maxLength={254} required/></label><label className="tm-profile-field"><span>Số điện thoại</span><input type="tel" value={form.phone} onChange={(event) => setField("phone", event.target.value)} autoComplete="tel" maxLength={24} placeholder="09xx xxx xxx"/></label><div className="tm-profile-readonly-field"><span>Loại tài khoản</span><strong>{user.role}</strong><small>Trường này do hệ thống quản lý.</small></div></div>
                {saveMessage && <div className={`tm-profile-save-message ${saveMessage.startsWith("Đã lưu") ? "is-success" : "is-error"}`} role="status">{saveMessage}</div>}
                <div className="tm-profile-form-actions"><button type="button" className="tm-profile-cancel-btn" onClick={() => { setForm({ name: user.name, email: user.email, phone: user.phone }); setEditMode(false); setSaveMessage(""); }}>Hủy bỏ</button><button type="submit" className="tm-profile-primary-btn" disabled={saving}>{saving ? "Đang lưu…" : "Lưu thay đổi →"}</button></div>
              </form>}
            </section>}

            {["history", "bus", "flight", "train"].includes(activeSection) && <section className="tm-profile-panel tm-profile-history-panel">
              <div className="tm-profile-panel-heading"><div><p className="tm-profile-eyebrow">MỌI HÀNH TRÌNH, MỘT NƠI</p><h2>{sectionTitle}</h2><p>{activeSection === "history" ? "Toàn bộ booking xe khách, máy bay và tàu hỏa gắn với tài khoản." : `Các booking ${TRANSPORTS[activeSection].label.toLowerCase()} được tìm thấy trong lịch sử tài khoản.`}</p></div><button type="button" className="tm-profile-refresh" onClick={loadHistory} disabled={historyLoading}><span className={historyLoading ? "tm-profile-spin" : ""}>↻</span> {historyLoading ? "Đang tải…" : "Làm mới"}</button></div>
              <div className="tm-profile-history-toolbar"><div className="tm-profile-history-tabs" role="tablist" aria-label="Lọc phương tiện">{Object.entries(TRANSPORTS).map(([key, item]) => <button type="button" role="tab" aria-selected={historyFilter === key} className={historyFilter === key ? "is-active" : ""} key={key} onClick={() => { setHistoryFilter(key); if (activeSection !== "history" && key !== "all") setActiveSection(key); else if (key === "all") setActiveSection("history"); }}>{item.icon} {item.shortLabel}<span>{counts[key]}</span></button>)}</div><label className="tm-profile-history-search"><span>⌕</span><input type="search" value={historyQuery} onChange={(event) => setHistoryQuery(event.target.value)} placeholder="Tìm mã vé, hành trình…" aria-label="Tìm lịch sử đặt vé"/></label></div>
              {historyError && <div className="tm-profile-history-warning" role="alert"><strong>Chưa tải được lịch sử</strong><p>{historyError}</p><small>Kiểm tra endpoint GET /api/profile/history và việc đăng ký profile_history_bp trong Flask.</small></div>}
              {historyLoading ? <div className="tm-profile-history-loading"><span className="tm-profile-spinner"/> Đang tải lịch sử đặt vé…</div> : filteredBookings.length ? <div className="tm-profile-table-wrap"><table className="tm-profile-table"><thead><tr><th>Phương tiện</th><th>Mã đặt chỗ / Hành trình</th><th>Khởi hành</th><th>Trạng thái</th><th>Tổng tiền</th><th/></tr></thead><tbody>{filteredBookings.map((booking, index) => <BookingRow key={`${booking.__transport}-${booking.__code}-${index}`} booking={booking}/>)}</tbody></table></div> : <div className="tm-profile-history-empty"><span>▤</span><strong>{historyLoaded ? "Chưa có booking phù hợp" : "Lịch sử đặt vé"}</strong><p>{historyError ? "Hãy thử tải lại sau khi kiểm tra kết nối API." : "Chưa có booking trong phương tiện hoặc bộ lọc đang chọn."}</p>{activeSection !== "history" && <button type="button" onClick={() => openSection("history")}>Xem tất cả phương tiện</button>}</div>}
              <div className="tm-profile-history-foot">Lịch sử hiển thị theo dữ liệu backend. Booking máy bay/tàu cũ được liên kết theo email đã lưu tại thời điểm đặt.</div>
            </section>}
          </div>
        </div>
        <div className="tm-profile-footer-note"><span>✦</span> Travel Mini · Cùng bạn đi xa hơn, theo cách dễ dàng hơn.</div>
      </main>
    </div>
  );
}
