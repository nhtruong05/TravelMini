import { useCallback, useEffect, useMemo, useState } from "react";
import { RotateCcw, Clock, Wallet, CheckCircle2, X } from "lucide-react";
import AdminLayout from "../../components/layout/AdminLayout";
import { useAuthStore } from "../../store/authStore";

/* ------------------------------ API ------------------------------ */
const getToken = () => useAuthStore.getState().token;

async function request(url, options = {}) {
  const token = getToken();
  const response = await fetch(url, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
  });
  const text = await response.text();
  let data;
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    throw new Error("Máy chủ trả về dữ liệu không hợp lệ.");
  }
  if (!response.ok || data.success === false) {
    throw new Error(data.message || data.error || `Yêu cầu thất bại (HTTP ${response.status}).`);
  }
  return data;
}

// Bus có route riêng trong bus.py, flight/train dùng routes/refunds.py
const base = (item) =>
  item.orderType === "BUS"
    ? `/api/bus/admin/refunds/${encodeURIComponent(item.id)}`
    : `/api/refunds/admin/${encodeURIComponent(item.id)}`;

/* ---------------------------- Hằng số ---------------------------- */
const money = (n) =>
  new Intl.NumberFormat("vi-VN", { style: "currency", currency: "VND", maximumFractionDigits: 0 }).format(Number(n || 0));
const dateText = (v) =>
  v ? new Date(v).toLocaleString("vi-VN", { dateStyle: "short", timeStyle: "short" }) : "—";

const TYPE_LABEL = { BUS: "Xe khách", FLIGHT: "Máy bay", TRAIN: "Tàu hỏa" };
const TYPE_STYLE = {
  BUS: "bg-yellow-100 text-yellow-700",
  FLIGHT: "bg-blue-100 text-blue-700",
  TRAIN: "bg-purple-100 text-purple-700",
};
const STATUS_LABEL = {
  PENDING_REVIEW: "Chờ duyệt",
  APPROVED_PENDING_GATEWAY: "Đã duyệt, chờ hoàn tiền",
  PROCESSING: "Đang xử lý",
  REFUND_APPLYING: "Đang cập nhật",
  REFUNDED: "Đã hoàn tiền",
  REJECTED: "Từ chối",
};
const STATUS_STYLE = {
  PENDING_REVIEW: "bg-yellow-100 text-yellow-700",
  APPROVED_PENDING_GATEWAY: "bg-blue-100 text-blue-700",
  PROCESSING: "bg-blue-100 text-blue-700",
  REFUND_APPLYING: "bg-blue-100 text-blue-700",
  REFUNDED: "bg-green-100 text-green-700",
  REJECTED: "bg-red-100 text-red-700",
};
const WAITING = ["APPROVED_PENDING_GATEWAY", "PROCESSING", "REFUND_APPLYING"];
const TABS = [
  { key: "PENDING_REVIEW", label: "Chờ duyệt" },
  { key: "WAITING", label: "Chờ hoàn tiền" },
  { key: "REFUNDED", label: "Đã hoàn tiền" },
  { key: "REJECTED", label: "Từ chối" },
  { key: "ALL", label: "Tất cả" },
];

const MODES = {
  APPROVE: {
    title: "Duyệt yêu cầu hoàn tiền",
    hint: "Sau khi duyệt, vé vẫn còn hiệu lực cho đến khi bạn xác nhận đã hoàn tiền.",
    label: "Ghi chú (không bắt buộc)",
    placeholder: "Ghi chú nội bộ",
    button: "Duyệt",
    color: "bg-primary hover:opacity-90",
  },
  REJECT: {
    title: "Từ chối yêu cầu hoàn tiền",
    hint: "Lý do sẽ được lưu lại và vé quay về trạng thái còn hiệu lực.",
    label: "Lý do từ chối",
    placeholder: "Ví dụ: Thông tin hủy vé không hợp lệ",
    button: "Từ chối",
    color: "bg-red-600 hover:bg-red-700",
    required: true,
  },
  CONFIRM: {
    title: "Xác nhận đã hoàn tiền",
    hint: "Hãy chắc chắn bạn đã chuyển tiền cho khách. Bước này hủy vé, trả chỗ về chuyến và không hoàn tác được.",
    label: "Mã giao dịch hoàn tiền (không bắt buộc)",
    placeholder: "Ví dụ: mã giao dịch trên cổng VNPay",
    button: "Đã hoàn tiền",
    color: "bg-green-600 hover:bg-green-700",
  },
};

/* ------------------------------ Modal ------------------------------ */
function Row({ label, children }) {
  return (
    <div className="flex items-start justify-between gap-4 py-2 text-sm">
      <span className="text-gray-500">{label}</span>
      <span className="text-right font-medium text-gray-800">{children}</span>
    </div>
  );
}

function DecisionModal({ state, onClose, onSubmit }) {
  const { mode, item } = state;
  const cfg = MODES[mode];
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const submit = async () => {
    if (cfg.required && text.trim().length < 5) {
      setError("Vui lòng nhập lý do (ít nhất 5 ký tự).");
      return;
    }
    setBusy(true);
    setError("");
    try {
      await onSubmit(text.trim());
    } catch (e) {
      setError(e.message || "Có lỗi xảy ra.");
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-gray-900/50 p-4"
      onClick={busy ? undefined : onClose}
    >
      <div className="w-full max-w-lg rounded-2xl bg-white shadow-xl" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between border-b border-gray-100 px-6 py-4">
          <h3 className="text-lg font-semibold text-gray-800">{cfg.title}</h3>
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            className="rounded-lg p-1 text-gray-400 hover:bg-gray-100 hover:text-gray-600"
            aria-label="Đóng"
          >
            <X size={18} />
          </button>
        </div>

        <div className="px-6 py-4">
          <div className="divide-y divide-gray-100 rounded-xl bg-gray-50 px-4">
            <Row label="Loại vé">{TYPE_LABEL[item.orderType] || item.orderType}</Row>
            <Row label="Mã đơn">
              <span className="font-mono text-xs">{item.bookingCode}</span>
            </Row>
            <Row label="Đã thanh toán">{money(item.requestedAmount)}</Row>
            <Row label="Mức hoàn">
              {item.refundPercent != null ? `${item.refundPercent}% = ` : ""}
              <span className="text-green-700">{money(item.refundAmount ?? item.requestedAmount)}</span>
            </Row>
            <Row label="Lý do của khách">{item.reason || "—"}</Row>
            <Row label="Ngày gửi">{dateText(item.createdAt)}</Row>
          </div>

          <p className="mt-3 text-xs text-gray-500">{cfg.hint}</p>

          <label className="mt-4 block text-sm">
            <span className="font-medium text-gray-700">
              {cfg.label} {cfg.required && <span className="text-red-500">*</span>}
            </span>
            <textarea
              rows={3}
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder={cfg.placeholder}
              className="mt-1 w-full rounded-xl border border-gray-300 px-3 py-2 text-sm focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/20"
            />
          </label>

          {error && <p className="mt-3 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p>}
        </div>

        <div className="flex justify-end gap-2 border-t border-gray-100 px-6 py-4">
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            className="rounded-xl border border-gray-300 px-4 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50"
          >
            Đóng
          </button>
          <button
            type="button"
            onClick={submit}
            disabled={busy}
            className={`rounded-xl px-4 py-2 text-sm font-semibold text-white disabled:opacity-60 ${cfg.color}`}
          >
            {busy ? "Đang xử lý…" : cfg.button}
          </button>
        </div>
      </div>
    </div>
  );
}

/* ------------------------------ Page ------------------------------ */
function Stat({ icon: Icon, tone, label, value, sub }) {
  return (
    <div className="flex items-center gap-4 rounded-2xl border border-gray-100 bg-white p-5 shadow-sm">
      <div className={`flex h-12 w-12 items-center justify-center rounded-xl ${tone}`}>
        <Icon size={22} />
      </div>
      <div>
        <p className="text-sm text-gray-500">{label}</p>
        <p className="text-2xl font-bold text-gray-800">{value}</p>
        {sub && <p className="text-xs text-gray-400">{sub}</p>}
      </div>
    </div>
  );
}

export default function RefundListPage() {
  const [items, setItems] = useState([]);
  const [tab, setTab] = useState("PENDING_REVIEW");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [modal, setModal] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    const [bus, other] = await Promise.allSettled([
      request("/api/bus/refunds"),
      request("/api/refunds/admin"),
    ]);
    const rows = [];
    const errors = [];
    if (bus.status === "fulfilled") rows.push(...(bus.value.items || []).map((x) => ({ ...x, orderType: "BUS" })));
    else errors.push(`Xe khách: ${bus.reason.message}`);
    if (other.status === "fulfilled") rows.push(...(other.value.items || []));
    else errors.push(`Máy bay/Tàu: ${other.reason.message}`);
    rows.sort((a, b) => String(b.createdAt || "").localeCompare(String(a.createdAt || "")));
    setItems(rows);
    setError(errors.join(" | "));
    setLoading(false);
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const visible = useMemo(
    () =>
      items.filter((x) =>
        tab === "ALL" ? true : tab === "WAITING" ? WAITING.includes(x.status) : x.status === tab
      ),
    [items, tab]
  );

  const stats = useMemo(() => {
    const amount = (x) => Number(x.refundAmount ?? x.requestedAmount ?? 0);
    const waiting = items.filter((x) => WAITING.includes(x.status));
    const refunded = items.filter((x) => x.status === "REFUNDED");
    return {
      pending: items.filter((x) => x.status === "PENDING_REVIEW").length,
      waiting: waiting.length,
      waitingAmount: waiting.reduce((s, x) => s + amount(x), 0),
      refunded: refunded.length,
      refundedAmount: refunded.reduce((s, x) => s + amount(x), 0),
    };
  }, [items]);

  const counts = { PENDING_REVIEW: stats.pending, WAITING: stats.waiting };

  async function submit(text) {
    const { mode, item } = modal;
    if (mode === "CONFIRM") {
      await request(`${base(item)}/confirm-refunded`, {
        method: "POST",
        body: JSON.stringify({ gatewayRefundRef: text }),
      });
    } else {
      await request(`${base(item)}/decision`, {
        method: "POST",
        body: JSON.stringify({ decision: mode, note: text }),
      });
    }
    setNotice(`Đã xử lý đơn ${item.bookingCode}.`);
    setModal(null);
    await load();
  }

  return (
    <AdminLayout title="Không gian quản trị">
      <div className="space-y-6">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h1 className="text-2xl font-bold text-gray-800">Quản lý hoàn tiền</h1>
            <p className="mt-1 text-sm text-gray-500">
              Duyệt yêu cầu hủy vé (xe khách, máy bay, tàu hỏa) và xác nhận khi đã hoàn tiền cho khách.
            </p>
          </div>
          <button
            type="button"
            onClick={load}
            disabled={loading}
            className="rounded-xl border border-gray-300 bg-white px-4 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50 disabled:opacity-50"
          >
            {loading ? "Đang tải…" : "Làm mới"}
          </button>
        </div>

        <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
          <Stat icon={Clock} tone="bg-yellow-50 text-yellow-500" label="Chờ duyệt" value={stats.pending} sub="Trạng thái PENDING_REVIEW" />
          <Stat icon={Wallet} tone="bg-blue-50 text-blue-500" label="Chờ hoàn tiền" value={stats.waiting} sub={`Cần hoàn ${money(stats.waitingAmount)}`} />
          <Stat icon={CheckCircle2} tone="bg-green-50 text-green-500" label="Đã hoàn tiền" value={stats.refunded} sub={`Tổng ${money(stats.refundedAmount)}`} />
        </div>

        {error && (
          <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
            {error}
          </div>
        )}
        {notice && (
          <div role="status" className="rounded-lg border border-green-200 bg-green-50 px-4 py-3 text-sm text-green-700">
            {notice}
          </div>
        )}

        <div className="card">
          <div className="mb-4 flex flex-wrap gap-4 border-b border-gray-100">
            {TABS.map((t) => (
              <button
                key={t.key}
                type="button"
                onClick={() => setTab(t.key)}
                className={`border-b-2 pb-2 text-sm font-medium transition-colors ${
                  tab === t.key
                    ? "border-primary text-primary"
                    : "border-transparent text-gray-400 hover:text-gray-600"
                }`}
              >
                {t.label}
                {counts[t.key] ? ` (${counts[t.key]})` : ""}
              </button>
            ))}
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-gray-100 text-left text-gray-500">
                  <th className="pb-2 font-medium">Loại</th>
                  <th className="pb-2 font-medium">Mã đơn</th>
                  <th className="pb-2 font-medium">Đã thanh toán</th>
                  <th className="pb-2 font-medium">Số tiền hoàn</th>
                  <th className="pb-2 font-medium">Lý do</th>
                  <th className="pb-2 font-medium">Ngày tạo</th>
                  <th className="pb-2 font-medium">Trạng thái</th>
                  <th className="pb-2 text-right font-medium">Thao tác</th>
                </tr>
              </thead>
              <tbody>
                {loading && (
                  <tr>
                    <td colSpan={8} className="py-10 text-center text-gray-400">
                      Đang tải dữ liệu…
                    </td>
                  </tr>
                )}
                {!loading && visible.length === 0 && (
                  <tr>
                    <td colSpan={8} className="py-10 text-center text-gray-400">
                      <RotateCcw className="mx-auto mb-2" size={26} />
                      Không có yêu cầu nào.
                    </td>
                  </tr>
                )}
                {!loading &&
                  visible.map((item) => (
                    <tr key={`${item.orderType}-${item.id}`} className="border-b border-gray-50 align-top hover:bg-gray-50">
                      <td className="py-3">
                        <span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${TYPE_STYLE[item.orderType] || "bg-gray-100 text-gray-600"}`}>
                          {TYPE_LABEL[item.orderType] || item.orderType}
                        </span>
                        {item.refundType === "PAYMENT_ONLY" && (
                          <div className="mt-1 text-xs text-orange-600">Thanh toán trùng</div>
                        )}
                      </td>
                      <td className="py-3 font-mono text-xs font-medium text-primary">{item.bookingCode}</td>
                      <td className="py-3 text-gray-700">{money(item.requestedAmount)}</td>
                      <td className="py-3 font-semibold text-gray-800">
                        {money(item.refundAmount ?? item.requestedAmount)}
                        {item.refundPercent != null && (
                          <div className="text-xs font-normal text-gray-500">{item.refundPercent}%</div>
                        )}
                      </td>
                      <td className="max-w-xs py-3 pr-4 text-gray-600">
                        {item.reason || "—"}
                        {item.adminNote && <div className="mt-1 text-xs text-gray-400">Admin: {item.adminNote}</div>}
                      </td>
                      <td className="whitespace-nowrap py-3 text-gray-500">{dateText(item.createdAt)}</td>
                      <td className="py-3">
                        <span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${STATUS_STYLE[item.status] || "bg-gray-100 text-gray-600"}`}>
                          {STATUS_LABEL[item.status] || item.status}
                        </span>
                      </td>
                      <td className="whitespace-nowrap py-3 text-right">
                        {item.status === "PENDING_REVIEW" && (
                          <div className="flex justify-end gap-2">
                            <button
                              type="button"
                              onClick={() => setModal({ mode: "APPROVE", item })}
                              className="rounded-lg bg-primary px-3 py-1.5 text-xs font-semibold text-white hover:opacity-90"
                            >
                              Duyệt
                            </button>
                            <button
                              type="button"
                              onClick={() => setModal({ mode: "REJECT", item })}
                              className="rounded-lg bg-white px-3 py-1.5 text-xs font-semibold text-red-600 ring-1 ring-red-200 hover:bg-red-50"
                            >
                              Từ chối
                            </button>
                          </div>
                        )}
                        {WAITING.includes(item.status) && (
                          <button
                            type="button"
                            onClick={() => setModal({ mode: "CONFIRM", item })}
                            className="rounded-lg bg-green-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-green-700"
                          >
                            Đã hoàn tiền
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        </div>

        <p className="text-xs text-gray-400">
          Bước 1: bấm Duyệt (vé vẫn còn hiệu lực). Bước 2: hoàn tiền cho khách ngoài hệ thống, rồi bấm Đã hoàn tiền để hủy vé và trả chỗ.
        </p>
      </div>

      {modal && <DecisionModal state={modal} onClose={() => setModal(null)} onSubmit={submit} />}
    </AdminLayout>
  );
}