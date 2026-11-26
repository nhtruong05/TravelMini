import { useState } from 'react';

const money = n => new Intl.NumberFormat('vi-VN', { style: 'currency', currency: 'VND', maximumFractionDigits: 0 }).format(Number(n || 0));

async function callApi(url, options = {}) {
  const token = sessionStorage.getItem('access_token');
  const response = await fetch(url, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
  });
  const text = await response.text();
  let data;
  try { data = text ? JSON.parse(text) : {}; } catch { throw new Error('Máy chủ trả về dữ liệu không hợp lệ.'); }
  if (response.status === 401) throw new Error('Bạn cần đăng nhập để hủy vé.');
  if (!response.ok || data.success === false) throw new Error(data.message || `Yêu cầu thất bại (HTTP ${response.status}).`);
  return data;
}

/**
 * kind: 'flight' | 'train'
 * onDone: gọi sau khi gửi yêu cầu thành công (để tải lại booking)
 */
export default function CancelBookingButton({ kind, bookingCode, onDone, className = '' }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [isError, setIsError] = useState(false);

  async function handleClick() {
    setBusy(true); setMessage(''); setIsError(false);
    try {
      const base = `/api/refunds/${kind}/bookings/${encodeURIComponent(bookingCode)}`;
      const preview = await callApi(`${base}/cancel-preview`);
      const ok = window.confirm(
        `Hủy vé ${bookingCode}?\n\nCòn ${preview.hoursLeft} giờ trước giờ khởi hành.\n` +
        `Hoàn ${preview.percent}% = ${money(preview.refundAmount)} (đã thanh toán ${money(preview.paidAmount)}).\n\n` +
        'Yêu cầu sẽ được quản trị viên xét duyệt.'
      );
      if (!ok) return;
      const result = await callApi(`${base}/cancel`, { method: 'POST', body: JSON.stringify({}) });
      setMessage(result.message || 'Đã gửi yêu cầu hủy vé.');
      if (onDone) onDone();
    } catch (e) {
      setIsError(true);
      setMessage(e.message);
    } finally {
      setBusy(false);
    }
  }

  return <div>
    <button type="button" className={className} disabled={busy} onClick={handleClick}>
      {busy ? 'Đang xử lý…' : 'Hủy vé'}
    </button>
    {message && <p role={isError ? 'alert' : 'status'} style={{ color: isError ? '#b42318' : '#067647', marginTop: 8 }}>{message}</p>}
  </div>;
}
