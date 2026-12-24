const $ = (id) => document.getElementById(id);
chrome.runtime.sendMessage({ type: 'tabs' }, (r) => { $('tab').textContent = r.text; });
for (const [id, send] of [['probe', false], ['send', true]]) {
  $(id).onclick = () => {
    if (send && !confirm('Gửi đúng 1 yêu cầu tạo ảnh x1 lên tab Flow ẩn?')) return;
    $('probe').disabled = $('send').disabled = true;
    $('out').textContent = 'Đang chạy ở nền. Có thể đóng popup; kết quả lưu vào Downloads/gflow-spike/.';
    chrome.runtime.sendMessage({ type: 'run', send });
  };
}
$('dl').onclick = () => {
  const url = $('url').value.trim();
  if (!/^https:\/\/lh3\.googleusercontent\.com\/asb\//.test(url)) { $('out').textContent = 'Link không phải ảnh Flow.'; return; }
  chrome.runtime.sendMessage({ type: 'download', url }, (r) => { $('out').textContent = r; });
};
