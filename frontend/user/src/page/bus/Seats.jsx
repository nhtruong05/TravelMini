import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { api, getSessionId  } from "../../config/bus.js";
import "../../css/bus-seats.css";

const busApi = api;
const MAX_SELECTABLE_SEATS = 8;
const DOUBLE_SLEEPRER_MARKUP = 1.25; // Giá mẫu: giường đôi cao hơn 25%; backend phải dùng cùng quy tắc.

function normalizeText(value) {
  return String(value || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

function formatDate(value) {
  if (!value) return "—";
  const raw = String(value);
  const parsed = new Date(/^\d{4}-\d{2}-\d{2}$/.test(raw) ? `${raw}T12:00:00` : raw);
  if (Number.isNaN(parsed.getTime())) return "—";
  return new Intl.DateTimeFormat("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    timeZone: "Asia/Ho_Chi_Minh",
  }).format(parsed);
}

function formatTime(value) {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "—";
  return new Intl.DateTimeFormat("vi-VN", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    timeZone: "Asia/Ho_Chi_Minh",
  }).format(parsed);
}

function formatVND(value) {
  return new Intl.NumberFormat("vi-VN", {
    style: "currency",
    currency: "VND",
    maximumFractionDigits: 0,
  }).format(Number(value) || 0);
}

function durationText(minutes) {
  const value = Number(minutes);
  if (!Number.isFinite(value) || value <= 0) return "—";
  const hours = Math.floor(value / 60);
  const remainingMinutes = value % 60;
  if (hours && remainingMinutes) return `${hours} giờ ${remainingMinutes} phút`;
  if (hours) return `${hours} giờ`;
  return `${remainingMinutes} phút`;
}

function getBusSessionId() {
  const key = "travel_mini_bus_session_id";
  let sessionId = sessionStorage.getItem(key);
  if (!sessionId) {
    sessionId = globalThis.crypto?.randomUUID?.() || `tm-${Date.now()}-${Math.random().toString(36).slice(2)}`;
    sessionStorage.setItem(key, sessionId);
  }
  return sessionId;
}

const seatLabel = (seat) => seat.seatNumber || seat.label || seat.id || seat._id || "?";
const seatId = (seat) => String(seat.id ?? seat._id ?? seat.seatNumber ?? "");
const statusOf = (seat) => String(seat.status || "AVAILABLE").toUpperCase();
const deckOf = (seat) => Number(seat.deck ?? seat.floor ?? 1) || 1;
const rowOf = (seat) => Number(seat.row ?? seat.rowNumber ?? 1) || 1;
const columnOf = (seat) => Number(seat.column ?? seat.columnNumber ?? 1) || 1;

function formatDay(value) {
  if (!value) return "—";
  const raw = String(value);
  return formatDate(raw.includes("T") ? raw : `${raw}T12:00:00`);
}

function SeatIcon({ seat, selected, disabled, onClick, isDoubleSleeper }) {
  const status = statusOf(seat);
  const className = [
    "tm-seat",
    isDoubleSleeper ? "tm-seat-bed-double" : "tm-seat-bed-single",
    selected ? "is-selected" : "",
    status === "BOOKED" || status === "SOLD" ? "is-booked" : "",
    status === "HELD" ? "is-held" : "",
    disabled ? "is-disabled" : "",
  ].filter(Boolean).join(" ");

  return (
    <button
      type="button"
      className={className}
      onClick={onClick}
      disabled={disabled}
      aria-pressed={selected}
      aria-label={`Giường ${seatLabel(seat)}${selected ? ", đang chọn" : ""}${disabled ? ", không khả dụng" : ""}`}
      title={`${seatLabel(seat)} · ${selected ? "Đang chọn" : status === "AVAILABLE" ? "Còn trống" : status === "HELD" ? "Đang được giữ" : "Đã bán"}`}
    >
      <span className="tm-seat-back" aria-hidden="true" />
      <span className="tm-seat-number">{seatLabel(seat)}</span>
    </button>
  );
}

export default function Seats() {
  const { tripId = "" } = useParams();

  const sessionId = useMemo(() => getSessionId(), []);
  const location = useLocation();
  const navigate = useNavigate();
  const query = useMemo(() => new URLSearchParams(location.search), [location.search]);
  const holdInFlight = useRef(false);

  const [trip, setTrip] = useState(null);
  const [seats, setSeats] = useState([]);
  const [selectedIds, setSelectedIds] = useState([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [holding, setHolding] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [activeDeck, setActiveDeck] = useState(1);

  const load = useCallback(async ({ silent = false, preserveError = false } = {}) => {
    if (!tripId) {
      setError("Thiếu mã chuyến xe trong đường dẫn.");
      setLoading(false);
      return;
    }

    if (silent) setRefreshing(true);
    else setLoading(true);

    try {
      const [tripResult, seatResult] = await Promise.all([
        busApi(`/api/bus/trips/${encodeURIComponent(tripId)}`),
        busApi(`/api/bus/trips/${encodeURIComponent(tripId)}/seats`),
      ]);

      setTrip(tripResult?.trip || tripResult?.item || null);
      const nextSeats = Array.isArray(seatResult?.items) ? seatResult.items : [];
      setSeats(nextSeats);
      setSelectedIds((previous) => previous.filter((id) =>
        nextSeats.some((seat) => seatId(seat) === id && statusOf(seat) === "AVAILABLE")
      ));
      if (!preserveError) setError("");
    } catch (err) {
      setError(err?.message || "Không thể tải sơ đồ giường. Vui lòng thử tải lại.");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [tripId]);

  useEffect(() => {
    load();
  }, [load]);

  const vehicleText = normalizeText(`${trip?.vehicleType || ""} ${trip?.vehicleCategory || ""} ${trip?.busType || ""}`);
  const doubleSeatCount = seats.filter((seat) => /DOUBLE/.test(String(seat.seatType || "").toUpperCase())).length;
  const singleSeatCount = seats.filter((seat) => /SINGLE/.test(String(seat.seatType || "").toUpperCase())).length;
  const isExplicitDouble = /giuong.*doi|double sleeper|double_sleep|double-deck double/i.test(vehicleText);
  const isExplicitSingle = /giuong.*don|single sleeper|single_sleep/i.test(vehicleText);
  const isDoubleSleeper = isExplicitDouble || (!isExplicitSingle && doubleSeatCount > singleSeatCount);
  const decks = useMemo(
    () => [...new Set(seats.map(deckOf))].sort((a, b) => a - b),
    [seats]
  );

  useEffect(() => {
    if (decks.length && !decks.includes(activeDeck)) setActiveDeck(decks[0]);
  }, [decks, activeDeck]);

  const visibleSeats = useMemo(
    () => seats.filter((seat) => deckOf(seat) === activeDeck),
    [seats, activeDeck]
  );

  const rows = useMemo(() => {
    const grouped = new Map();
    visibleSeats.forEach((seat) => {
      const row = rowOf(seat);
      if (!grouped.has(row)) grouped.set(row, []);
      grouped.get(row).push(seat);
    });
    return [...grouped.entries()]
      .sort((a, b) => a[0] - b[0])
      .map(([row, rowSeats]) => ({
        row,
        seats: rowSeats.sort((a, b) => columnOf(a) - columnOf(b)),
      }));
  }, [visibleSeats]);

  const selectedSeats = useMemo(
    () => selectedIds.map((id) => seats.find((seat) => seatId(seat) === id)).filter(Boolean),
    [selectedIds, seats]
  );

  // trip.price is treated as the single-bed base price when a bed has no explicit price.
  // Keep this percentage in sync with the backend before using it for real payment.
  const singleSleeperPrice = Number(trip?.singleSleeperPrice ?? trip?.basePrice ?? trip?.price ?? 0);
  const doubleSleeperPrice = Number(
    trip?.doubleSleeperPrice ?? Math.round(singleSleeperPrice * DOUBLE_SLEEPRER_MARKUP)
  );

  const priceOfSeat = useCallback((seat) => {
    if (seat?.price != null && Number.isFinite(Number(seat.price))) return Number(seat.price);
    const type = String(seat?.seatType || "").toUpperCase();
    if (type.includes("DOUBLE")) return doubleSleeperPrice;
    if (type.includes("SINGLE")) return singleSleeperPrice;
    return isDoubleSleeper ? doubleSleeperPrice : singleSleeperPrice;
  }, [doubleSleeperPrice, isDoubleSleeper, singleSleeperPrice]);

  const total = selectedSeats.reduce((sum, seat) => sum + priceOfSeat(seat), 0);
  const availableCount = seats.filter((seat) => statusOf(seat) === "AVAILABLE").length;
  const routeTitle = `${trip?.originName || query.get("origin") || "Điểm đi"} → ${trip?.destinationName || query.get("destination") || "Điểm đến"}`;
  const hasTwoDecks = decks.includes(1) && decks.includes(2);

  function toggleSeat(seat) {
    if (statusOf(seat) !== "AVAILABLE") return;
    const id = seatId(seat);
    if (!id) {
      setNotice("Ghế này chưa có mã định danh hợp lệ. Vui lòng tải lại sơ đồ.");
      return;
    }
    setNotice("");
    setError("");
    setSelectedIds((current) => {
      if (current.includes(id)) return current.filter((selectedId) => selectedId !== id);
      if (current.length >= MAX_SELECTABLE_SEATS) {
        setNotice(`Bạn có thể chọn tối đa ${MAX_SELECTABLE_SEATS} chỗ trong một lượt.`);
        return current;
      }
      return [...current, id];
    });
  }

  async function continueToCheckout() {
    if (holdInFlight.current || holding) return;
    if (!selectedIds.length) {
      setNotice("Vui lòng chọn ít nhất một giường trước khi tiếp tục.");
      return;
    }

    holdInFlight.current = true;
    setHolding(true);
    setError("");
    setNotice("");

    try {
      const result = await busApi("/api/bus/seat-holds", {
        method: "POST",
        body: JSON.stringify({ tripId, seatIds: selectedIds, sessionId }),
      });
      const holdId = result?.hold?.id || result?.holdId || result?.hold?.holdId || result?.id;
      if (!holdId) throw new Error("Máy chủ chưa trả về mã giữ chỗ. Vui lòng tải lại sơ đồ giường.");
      const params = new URLSearchParams({ holdId: String(holdId), tripId });
      navigate(`/bus/checkout?${params.toString()}`);
    } catch (err) {
      const message = err?.message || "Không thể giữ giường. Vui lòng thử chọn lại.";
      setError(message);
      // Refresh the map without clearing the hold error message.
      await load({ silent: true, preserveError: true });
    } finally {
      holdInFlight.current = false;
      setHolding(false);
    }
  }

  if (loading) {
    return (
      <div className="tm-seat-page">
        <div className="tm-seat-loading">
          <span className="tm-seat-spinner" />
          <b>Đang tải sơ đồ giường…</b>
          <span>Travel Mini đang kiểm tra chỗ còn trống.</span>
        </div>
      </div>
    );
  }

  return (
    <div className="tm-seat-page">
      <header className="tm-seat-header">
        <Link to="/" className="tm-seat-brand">
          <span className="tm-seat-brand-mark">TM</span>
          <span><b>TRAVEL MINI</b><small>Đi đâu cũng tiện</small></span>
        </Link>
        <nav>
          <Link to="/">Trang chủ</Link>
          <Link className="active" to="/bus/search">Vé xe khách</Link>
          <Link to="/bus/bookings">Đơn của tôi</Link>
        </nav>
        <Link className="tm-seat-account" to={sessionStorage.getItem("access_token") ? "/profile" : "/login"}>
          {sessionStorage.getItem("access_token") ? "Tài khoản" : "Đăng nhập"}
        </Link>
      </header>

      <main className="tm-seat-main">
        <div className="tm-seat-breadcrumb">
          <Link to="/bus/search">Vé xe khách</Link><span>›</span>
          <Link to={`/bus/results?${query.toString()}`}>Kết quả tìm kiếm</Link><span>›</span>
          <b>Chọn giường</b>
        </div>

        <section className="tm-seat-stepper" aria-label="Tiến trình đặt vé">
          <div className="done"><span>✓</span><b>Tìm chuyến</b></div><i className="done-line" />
          <div className="current"><span>2</span><b>Chọn giường</b></div><i />
          <div><span>3</span><b>Thông tin</b></div><i />
          <div><span>4</span><b>Thanh toán</b></div>
        </section>

        {error && (
          <div className="tm-seat-alert" role="alert">
            <span>!</span><div><b>Chưa thể tiếp tục</b><p>{error}</p></div>
            <button type="button" onClick={() => load({ silent: true })}>Tải lại</button>
          </div>
        )}
        {notice && <div className="tm-seat-notice" role="status">ⓘ {notice}</div>}

        {trip && (
          <section className="tm-seat-trip-card">
            <div className="tm-seat-operator">
              <span>{trip.providerLogoText || trip.provider?.slice(0, 2) || "TM"}</span>
              <div><b>{trip.provider || "Nhà xe"}</b><small>{trip.vehicleType || "Xe khách"} · Mã chuyến {trip.code || trip.id || tripId}</small></div>
            </div>
            <div className="tm-seat-route">
              <div><b>{formatTime(trip.departureAt)}</b><strong>{trip.originName || query.get("origin") || "Điểm đi"}</strong><small>{trip.originCity || ""}</small></div>
              <div className="tm-seat-route-middle"><small>{durationText(trip.durationMinutes)}</small><span><i />➜<i /></span><small>{formatDay(trip.departureAt || query.get("date"))}</small></div>
              <div className="tm-seat-route-end"><b>{formatTime(trip.arrivalAt)}</b><strong>{trip.destinationName || query.get("destination") || "Điểm đến"}</strong><small>{trip.destinationCity || ""}</small></div>
            </div>
          </section>
        )}

        <div className="tm-seat-content">
          <section className="tm-seat-map-card">
            <div className="tm-seat-card-heading">
              <div><span className="tm-seat-eyebrow">BƯỚC 02 / 04</span><h1>Chọn giường nằm</h1><p>Chọn giường còn trống trên tầng dưới hoặc tầng trên.</p></div>
              <button className="tm-seat-refresh" type="button" onClick={() => load({ silent: true })} disabled={refreshing}>
                {refreshing ? "Đang cập nhật…" : "↻ Cập nhật giường"}
              </button>
            </div>

            <div className="tm-seat-vehicle-pill">
              <span className="tm-seat-vehicle-icon">▤</span>
              <span><b>{isDoubleSleeper ? "Xe giường nằm đôi" : "Xe giường nằm đơn"}</b><small>{isDoubleSleeper ? "2 dãy giường · 2 tầng" : "3 dãy giường · 2 tầng"}</small></span>
            </div>

            <div className="tm-seat-legend">
              <span><i className="legend-available" /> Còn trống</span>
              <span><i className="legend-selected" /> Đang chọn</span>
              <span><i className="legend-held" /> Đang giữ</span>
              <span><i className="legend-booked" /> Đã bán</span>
            </div>

            {decks.length > 1 && (
              <div className="tm-seat-deck-tabs" role="tablist" aria-label="Tầng xe">
                {decks.map((deck) => (
                  <button role="tab" aria-selected={activeDeck === deck} className={activeDeck === deck ? "active" : ""} key={deck} type="button" onClick={() => setActiveDeck(deck)}>
                    Tầng {deck === 1 ? "dưới" : deck === 2 ? "trên" : deck}
                  </button>
                ))}
              </div>
            )}

            {!hasTwoDecks && seats.length > 0 && (
              <div className="tm-seat-data-warning" role="note">
                Sơ đồ API hiện chỉ có {decks.length || 1} tầng. Để đặt giường ở cả tầng dưới và tầng trên, dữ liệu chuyến xe cần có ghế với <code>deck: 1</code> và <code>deck: 2</code>.
              </div>
            )}

            <div className={`tm-seat-bus-frame ${isDoubleSleeper ? "is-double-sleeper" : "is-single-sleeper"}`}>
              <div className="tm-seat-driver"><span>ĐẦU XE</span><span className="tm-seat-steering">◉</span></div>

              {rows.length ? (
                <div className={`tm-seat-grid ${isDoubleSleeper ? "tm-seat-grid-double" : "tm-seat-grid-single"}`}>
                  {rows.map(({ row, seats: rowSeats }) => {
                    const ordered = [...rowSeats].sort((a, b) => columnOf(a) - columnOf(b));
                    const rowLayout = isDoubleSleeper
                      ? [ordered[0] || null, "AISLE", ordered[1] || null]
                      : [ordered[0] || null, ordered[1] || null, "AISLE", ordered[2] || null];
                    return (
                      <div className="tm-seat-row" key={row}>
                        <small className="tm-seat-row-label">{String(row).padStart(2, "0")}</small>
                        {rowLayout.map((seat, index) => {
                          if (seat === "AISLE") return <span key={`aisle-${row}-${index}`} className="tm-seat-aisle tm-seat-central-aisle" aria-hidden="true" />;
                          if (!seat) return <span key={`empty-${row}-${index}`} className="tm-seat-empty-slot" aria-hidden="true" />;
                          return (
                            <SeatIcon
                              key={seatId(seat)}
                              seat={seat}
                              selected={selectedIds.includes(seatId(seat))}
                              disabled={statusOf(seat) !== "AVAILABLE" || holding}
                              onClick={() => toggleSeat(seat)}
                              isDoubleSleeper={isDoubleSleeper}
                            />
                          );
                        })}
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div className="tm-seat-empty"><b>Chuyến xe chưa có sơ đồ giường</b><p>Nhà xe chưa cấu hình chỗ nằm cho chuyến này. Hãy quay lại chọn chuyến khác.</p><Link to={`/bus/results?${query.toString()}`}>Quay lại kết quả</Link></div>
              )}
              <div className="tm-seat-bus-back">CUỐI XE</div>
            </div>

            <div className="tm-seat-map-foot"><span>● {availableCount} chỗ còn trống</span><span>Tối đa {MAX_SELECTABLE_SEATS} chỗ / lượt</span></div>
          </section>

          <aside className="tm-seat-summary">
            <div className="tm-seat-summary-title"><h2>Tóm tắt chuyến đi</h2><span>TRAVEL MINI</span></div>
            <div className="tm-seat-summary-route"><b>{trip?.originName || query.get("origin") || "Điểm đi"}</b><span>↓</span><b>{trip?.destinationName || query.get("destination") || "Điểm đến"}</b></div>
            <div className="tm-seat-summary-meta">
              <span>Ngày khởi hành</span><b>{formatDay(trip?.departureAt || query.get("date"))}</b>
              <span>Nhà xe</span><b>{trip?.provider || "—"}</b>
              <span>Loại xe</span><b>{trip?.vehicleType || (isDoubleSleeper ? "Giường nằm đôi" : "Giường nằm đơn")}</b>
            </div>
            <div className="tm-seat-summary-divider" />
            <div className="tm-seat-picked-heading"><b>Giường đã chọn</b><span>{selectedSeats.length}/{MAX_SELECTABLE_SEATS}</span></div>
            {selectedSeats.length ? (
              <div className="tm-seat-picked-list">
                {selectedSeats.map((seat) => {
                  const type = String(seat.seatType || "").toUpperCase();
                  const typeLabel = type.includes("DOUBLE") ? "Giường đôi" : type.includes("SINGLE") ? "Giường đơn" : isDoubleSleeper ? "Giường đôi" : "Giường đơn";
                  return (
                    <div className="tm-seat-picked-item" key={seatId(seat)}>
                      <span className="tm-seat-picked-chip">{seatLabel(seat)}</span>
                      <span className="tm-seat-picked-type">{typeLabel}</span>
                      <strong>{formatVND(priceOfSeat(seat))}</strong>
                      <button type="button" aria-label={`Bỏ chọn ${seatLabel(seat)}`} onClick={() => toggleSeat(seat)}>×</button>
                    </div>
                  );
                })}
              </div>
            ) : <p className="tm-seat-no-selection">Bạn chưa chọn giường. Chọn giường trên sơ đồ để xem tổng tiền.</p>}

            <div className="tm-seat-total"><span>Tạm tính</span><strong>{formatVND(total)}</strong></div>
            <p className="tm-seat-hold-note"><span>◷</span> Giường được giữ trong 10 phút sau khi bạn bấm tiếp tục.</p>
            <button className="tm-seat-continue" type="button" onClick={continueToCheckout} disabled={!selectedIds.length || holding || !seats.length}>
              {holding ? <><span className="tm-seat-button-spinner" /> Đang giữ chỗ…</> : <>Tiếp tục <span>→</span></>}
            </button>
            <Link className="tm-seat-back-link" to={`/bus/results?${query.toString()}`}>← Chọn chuyến khác</Link>
            <div className="tm-seat-safe-note"><span>✓</span><p><b>Đặt vé an tâm</b><small>Kiểm tra lại giường và giá trước khi thanh toán.</small></p></div>
          </aside>
        </div>

        <footer className="tm-seat-footer">© {new Date().getFullYear()} Travel Mini · Nền tảng đặt vé xe khách tiện lợi.</footer>
      </main>
    </div>
  );
}
