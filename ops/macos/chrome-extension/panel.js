const counts = document.getElementById("counts");
async function refresh() {
  const {captured = 0, results = [], lastRun} = await chrome.storage.local.get(["captured", "results", "lastRun"]);
  counts.textContent = [
    `${captured} reactions sent to Icarus in this scan`,
    lastRun && `Last completed ${new Date(lastRun).toLocaleString()}`,
    ...results.map(item => `${item.count} · ${item.source}${item.error ? " · " + item.error : ""}`),
  ].filter(Boolean).join("\n");
}
chrome.storage.onChanged.addListener(refresh);
document.getElementById("run").onclick = async () => {
  await chrome.runtime.sendMessage({type: "run"});
  document.getElementById("message").textContent = "Scan started.";
};
refresh();
