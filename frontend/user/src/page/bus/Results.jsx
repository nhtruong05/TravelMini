import { useEffect, useMemo, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { api, durationText, formatDate, formatTime, formatVND } from "../../config/bus.js";
import "../../css/bus-results-redesign.css";

const FILTER_LIMIT = 10;

function dateLabel(value) {
  if (!value) return "Chưa chọn ngày";
  try {
    return formatDate(value.includes?.("T") ? value : `${value}T12:00:00`);
  } catch {
    return value;
  }
}

function initials(name) {
  const words = String(name || "TM").trim().split(/\s+/).filter(Boolean);
  if (words.length > 1) return `${words[0][0]}${words[1][0]}`.toUpperCase();
  return String(words[0] || "TM").slice(0, 2).toUpperCase();
}

function Icon({ name, size = 18 }) {
  const paths = {
    pin: <><path d="M20 10c0 5-8 11-8 11S4 15 4 10a8 8 0 1 1 16 0Z"/><circle cx="12" cy="10" r="2.5"/></>,
    calendar: <><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 10h18"/></>,
    clock: <><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></>,
    bus: <><rect x="5" y="3" width="14" height="17" rx="3"/><path d="M5 11h14M8 7h.01M16 7h.01M8 15h.01M16 15h.01M7 20v2M17 20v2"/></>,
    sliders: <><path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M2 14h4M10 8h4M18 16h4"/></>,
    shield: <><path d="M12 22s8-4 8-11V5l-8-3-8 3v6c0 7 8 11 8 11Z"/><path d="m9 12 2 2 4-4"/></>,
    arrow: <><path d="M5 12h14M13 6l6 6-6 6"/></>,
    refresh: <><path d="M20 7v5h-5M4 17v-5h5"/><path d="M5.5 9A7 7 0 0 1 17 6l3 6M4 12l3 6a7 7 0 0 0 11.5-3"/></>,
    seat: <><path d="M7 4a2 2 0 0 1 2 2v6h7a3 3 0 0 1 3 3v3H8a3 3 0 0 1-3-3V6a2 2 0 0 1 2-2Z"/><path d="M8 18v2M18 18v2"/></>,
    check: <path d="m5 12 4 4L19 6"/>,
    close: <path d="m6 6 12 12M18 6 6 18"/>,
  };
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">{paths[name] || paths.bus}</svg>;
}

export default function BusResults() {
  const location = useLocation();
  const navigate = useNavigate();
  const query = useMemo(() => new URLSearchParams(location.search), [location.search]);
  const origin = query.get("origin") || "";
  const originCode = query.get("originCode") || "";
  const destination = query.get("destination") || "";
  const destinationCode = query.get("destinationCode") || "";
  const date = query.get("date") || "";
  const passengers = Math.max(1, Number(query.get("passengers") || 1));

  const [items, setItems] = useState([]);
  const [pagination, setPagination] = useState({ page: 1, limit: FILTER_LIMIT, total: 0, pages: 0 });
  const [page, setPage] = useState(1);
  const [sort, setSort] = useState("recommended");
  const [minPrice, setMinPrice] = useState("");
  const [maxPrice, setMaxPrice] = useState("");
  const [time, setTime] = useState("");
  const [provider, setProvider] = useState("");
  const [vehicleType, setVehicleType] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    setPage(1);
  }, [origin, originCode, destination, destinationCode, date, sort, minPrice, maxPrice, time, provider, vehicleType]);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      if (!destination || !date) {
        setError("Thiếu điểm đến hoặc ngày đi. Hãy tìm lại chuyến xe.");
        setItems([]);
        setLoading(false);
        return;
      }
      setLoading(true);
      setError("");
      const params = new URLSearchParams({ destination, date, page: String(page), limit: String(FILTER_LIMIT), sort });
      if (origin) params.set("origin", origin);
      if (originCode) params.set("originCode", originCode);
      if (destinationCode) params.set("destinationCode", destinationCode);
      if (minPrice !== "") params.set("minPrice", minPrice);
      if (maxPrice !== "") params.set("maxPrice", maxPrice);
      if (time) params.set("time", time);
      if (provider.trim()) params.set("provider", provider.trim());
      if (vehicleType) params.set("vehicleType", vehicleType);
      try {
        const data = await api(`/api/bus/trips?${params.toString()}`);
        if (!cancelled) {
          setItems(Array.isArray(data.items) ? data.items : []);
          setPagination(data.pagination || { page: 1, limit: FILTER_LIMIT, total: 0, pages: 0 });
        }
      } catch (e) {
        if (!cancelled) {
          setItems([]);
          setPagination({ page: 1, limit: FILTER_LIMIT, total: 0, pages: 0 });
          setError(e?.message || "Không tìm được chuyến xe. Vui lòng thử lại.");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    load();
    return () => { cancelled = true; };
  }, [origin, originCode, destination, destinationCode, date, page, sort, minPrice, maxPrice, time, provider, vehicleType]);

  function openTrip(trip) {
    const params = new URLSearchParams();
    if (origin) params.set("origin", origin);
    if (originCode) params.set("originCode", originCode);
    if (destination) params.set("destination", destination);
    if (destinationCode) params.set("destinationCode", destinationCode);
    if (date) params.set("date", date);
    params.set("passengers", String(passengers));
    navigate(`/bus/trips/${encodeURIComponent(trip.id)}/seats?${params.toString()}`);
  }

  function resetFilters() {
    setSort("recommended");
    setMinPrice("");
    setMaxPrice("");
    setTime("");
    setProvider("");
    setVehicleType("");
    setPage(1);
  }

  const activeFilterCount = [minPrice !== "", maxPrice !== "", Boolean(time), Boolean(provider.trim()), Boolean(vehicleType)].filter(Boolean).length;

  return (
    <div className="brr-page">
      <header className="brr-header">
        <div className="brr-header-inner">
          <Link className="brr-brand" to="/" aria-label="Travel Mini - Trang chủ">
            <span className="brr-brand-icon">TM</span>
            <span className="brr-brand-words"><b>TRAVEL MINI</b><small>Đi đâu cũng tiện</small></span>
          </Link>
          <nav className="brr-nav" aria-label="Điều hướng chính">
            <Link to="/">Trang chủ</Link>
            <Link className="is-active" to="/bus/search">Vé xe khách</Link>
            <Link to="/bus/bookings">Đơn của tôi</Link>
          </nav>
          <Link className="brr-login" to={sessionStorage.getItem("access_token") ? "/profile" : "/login"}>
            {sessionStorage.getItem("access_token") ? "Tài khoản" : "Đăng nhập"}
          </Link>
        </div>
      </header>

      <main className="brr-main">
        <div className="brr-breadcrumb"><Link to="/">Trang chủ</Link><span>›</span><Link to="/bus/search">Vé xe khách</Link><span>›</span><b>Kết quả tìm kiếm</b></div>

        <section className="brr-journey-banner">
          <div className="brr-banner-top"><span className="brr-eyebrow">TÌM CHUYẾN XE KHÁCH</span><Link to="/bus/search">Thay đổi tìm kiếm <span>↗</span></Link></div>
          <div className="brr-journey-row">
            <div className="brr-journey-point"><span className="brr-point-icon"><Icon name="pin" size={19} /></span><div><small>Điểm đón</small><strong>{origin || "Điểm đi"}</strong>{originCode && <em>{originCode}</em>}</div></div>
            <div className="brr-journey-connector"><span /><Icon name="bus" size={20} /><span /></div>
            <div className="brr-journey-point"><span className="brr-point-icon brr-point-destination"><Icon name="pin" size={19} /></span><div><small>Điểm trả</small><strong>{destination || "Điểm đến"}</strong>{destinationCode && <em>{destinationCode}</em>}</div></div>
            <div className="brr-journey-divider" />
            <div className="brr-journey-detail"><span className="brr-detail-icon"><Icon name="calendar" size={19} /></span><div><small>Ngày khởi hành</small><strong>{dateLabel(date)}</strong></div></div>
            <div className="brr-journey-detail"><span className="brr-detail-icon"><Icon name="seat" size={19} /></span><div><small>Số hành khách</small><strong>{passengers} hành khách</strong></div></div>
          </div>
        </section>

        <section className="brr-title-row">
          <div><span className="brr-title-kicker">HÀNH TRÌNH CỦA BẠN</span><h1>Chọn chuyến xe phù hợp</h1><p>So sánh giờ khởi hành, nhà xe và giá vé trước khi đặt.</p></div>
          <div className="brr-result-count"><span className="brr-count-icon"><Icon name="bus" size={20} /></span><div><strong>{loading ? "…" : pagination.total}</strong><small>{loading ? "Đang tìm chuyến" : "chuyến xe phù hợp"}</small></div></div>
        </section>

        <div className="brr-layout">
          <aside className="brr-filter-card">
            <div className="brr-filter-heading"><span className="brr-filter-heading-icon"><Icon name="sliders" size={19} /></span><div><h2>Bộ lọc tìm kiếm</h2><p>Tìm chuyến phù hợp với bạn</p></div></div>
            {activeFilterCount > 0 && <div className="brr-active-filter-line"><span>{activeFilterCount} bộ lọc đang dùng</span><button type="button" onClick={resetFilters}>Xóa tất cả</button></div>}
            <label className="brr-field"><span>Sắp xếp theo</span><select value={sort} onChange={(e) => setSort(e.target.value)}><option value="recommended">Đề xuất phù hợp</option><option value="price">Giá thấp đến cao</option><option value="departure">Khởi hành sớm</option><option value="duration">Thời lượng ngắn</option></select></label>
            <div className="brr-field"><span>Khoảng giá <small>(VND / vé)</small></span><div className="brr-price-inputs"><label><span className="brr-sr-only">Giá thấp nhất</span><input aria-label="Giá thấp nhất" type="number" min="0" placeholder="Từ" value={minPrice} onChange={(e) => setMinPrice(e.target.value)} /></label><i>–</i><label><span className="brr-sr-only">Giá cao nhất</span><input aria-label="Giá cao nhất" type="number" min="0" placeholder="Đến" value={maxPrice} onChange={(e) => setMaxPrice(e.target.value)} /></label></div></div>
            <label className="brr-field"><span>Giờ khởi hành</span><select value={time} onChange={(e) => setTime(e.target.value)}><option value="">Tất cả thời gian</option><option value="morning">Buổi sáng · 05:00–12:00</option><option value="afternoon">Buổi chiều · 12:00–17:00</option><option value="evening">Buổi tối · 17:00–21:00</option><option value="night">Ban đêm · 21:00–05:00</option></select></label>
            <label className="brr-field"><span>Nhà xe</span><input type="text" placeholder="Nhập tên nhà xe" value={provider} onChange={(e) => setProvider(e.target.value)} /></label>
            <label className="brr-field"><span>Loại xe</span><select value={vehicleType} onChange={(e) => setVehicleType(e.target.value)}><option value="">Tất cả loại xe</option><option value="Xe giường nằm đơn">Giường nằm đơn</option><option value="Xe giường nằm đôi">Giường nằm đôi</option><option value="Limousine">Limousine</option></select></label>
            <button className="brr-reset-button" type="button" onClick={resetFilters}><Icon name="refresh" size={16} /> Đặt lại bộ lọc</button>
            <div className="brr-filter-trust"><span><Icon name="shield" size={17} /></span><p><b>Tìm vé an tâm</b><small>Kiểm tra kỹ thông tin điểm đón và điểm trả trước khi thanh toán.</small></p></div>
          </aside>

          <section className="brr-results" aria-live="polite">
            <div className="brr-results-toolbar"><div><h2>Chuyến xe dành cho bạn</h2><p>{origin || "Điểm đi"} <span>→</span> {destination || "Điểm đến"} <i>·</i> {dateLabel(date)}</p></div><button className="brr-reload" type="button" onClick={() => navigate(0)} disabled={loading}><Icon name="refresh" size={16} /> Làm mới</button></div>

            {loading && <div className="brr-state-card"><span className="brr-spinner"/><h3>Đang tìm chuyến xe tốt nhất</h3><p>Đang cập nhật lịch chạy và số chỗ còn trống.</p></div>}
            {!loading && error && <div className="brr-state-card brr-state-error"><span className="brr-state-symbol">!</span><h3>Chưa thể tải kết quả</h3><p>{error}</p><Link className="brr-primary-button" to="/bus/search">Tìm kiếm lại <Icon name="arrow" size={17}/></Link></div>}
            {!loading && !error && !items.length && <div className="brr-state-card"><span className="brr-state-symbol"><Icon name="bus" size={27}/></span><h3>Chưa tìm thấy chuyến xe phù hợp</h3><p>Thử xóa bớt bộ lọc hoặc thay đổi điểm đến và ngày khởi hành.</p><button className="brr-primary-button" type="button" onClick={resetFilters}>Xóa bộ lọc <Icon name="arrow" size={17}/></button></div>}

            {!loading && !error && items.map((trip) => (
              <article className="brr-trip-card" key={trip.id}>
                <div className="brr-trip-topline"><div className="brr-operator"><span className="brr-operator-logo">{trip.providerLogoText || initials(trip.provider)}</span><div><strong>{trip.provider || "Nhà xe"}</strong><span>{trip.vehicleType || "Xe khách"}</span></div></div><div className="brr-badges">{trip.destinationMatch?.type === "NEARBY" && <span className="brr-nearby-badge">Điểm trả lân cận</span>}{trip.stops === 0 && <span className="brr-direct-badge"><Icon name="check" size={13}/> Chạy thẳng</span>}</div></div>
                <div className="brr-trip-timeline">
                  <div className="brr-stop"><strong>{formatTime(trip.departureAt)}</strong><b>{trip.originName || origin || "Điểm đi"}</b><small>{trip.originCity || ""}</small></div>
                  <div className="brr-duration"><span>{durationText(Number(trip.durationMinutes || 0))}</span><div className="brr-timeline-line"><i/><span><Icon name="bus" size={16}/></span><i/></div><small>{trip.stops === 0 ? "Không dừng" : `${Number(trip.stops || 0)} điểm dừng`}</small></div>
                  <div className="brr-stop brr-stop-end"><strong>{formatTime(trip.arrivalAt)}</strong><b>{trip.destinationName || destination || "Điểm đến"}</b><small>{trip.destinationCity || ""}</small></div>
                </div>
                {trip.destinationMatch?.type === "NEARBY" && trip.destinationMatch?.note && <div className="brr-match-note"><Icon name="pin" size={15}/><span>{trip.destinationMatch.note}</span></div>}
                <div className="brr-trip-bottom"><div className="brr-trip-features"><span><Icon name="calendar" size={15}/>{dateLabel(trip.departureAt || date)}</span><span><Icon name="seat" size={16}/>{Number(trip.availableSeats || 0)} chỗ trống</span><span><Icon name="shield" size={15}/>Thông tin rõ ràng</span></div><div className="brr-price-block"><span>Giá vé từ</span><strong>{formatVND(trip.price)}</strong><small>/ hành khách</small><button className="brr-primary-button" type="button" onClick={() => openTrip(trip)}>Chọn chuyến <Icon name="arrow" size={17}/></button></div></div>
              </article>
            ))}

            {!loading && !error && pagination.pages > 1 && <div className="brr-pagination"><button type="button" disabled={page <= 1} onClick={() => setPage((current) => current - 1)}>← Trước</button><span>Trang <b>{page}</b> / {pagination.pages}</span><button type="button" disabled={page >= pagination.pages} onClick={() => setPage((current) => current + 1)}>Tiếp theo →</button></div>}
          </section>
        </div>
        <div className="brr-bottom-note"><Icon name="shield" size={18}/><span>Travel Mini giúp bạn so sánh chuyến xe dễ dàng. Vui lòng xác nhận điểm đón, điểm trả và điều kiện vé trước khi thanh toán.</span></div>
      </main>
      <footer className="brr-footer"><div className="brr-footer-inner"><span className="brr-footer-brand"><b>TRAVEL MINI</b> <i>·</i> Đi đâu cũng tiện</span><span>© {new Date().getFullYear()} Travel Mini</span></div></footer>
    </div>
  );
}
