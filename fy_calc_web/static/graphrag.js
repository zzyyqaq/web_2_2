async function fetchJSON(url, opts) {
  const res = await fetch(url, opts);
  if (res.status === 401) {
    window.location.href = `/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`;
    throw new Error("auth required");
  }
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `HTTP ${res.status}`);
  }
  return res.json();
}

function fmt(v) {
  if (v === null || v === undefined) return "null";
  if (typeof v === "number") return Number.isFinite(v) ? v.toFixed(6).replace(/\.?0+$/, "") : "NaN";
  return String(v);
}

function setCenter(center) {
  const root = document.getElementById("center");
  const items = [
    ["feature", center.feature],
    ["value", center.value],
    ["missing", center.missing],
    ["violation", center.violation],
    ["pvi", center.pvi],
    ["idx", center.idx],
    ["point", center.point],
    ["station", center.station],
  ];
  root.innerHTML = "";
  for (const [k, v] of items) {
    const div = document.createElement("div");
    div.className = "stat";
    div.innerHTML = `<div class="k">${k}</div><div class="v">${fmt(v)}</div>`;
    root.appendChild(div);
  }
}

function setNeighbors(rows) {
  const tbody = document.querySelector("#neighborsTable tbody");
  tbody.innerHTML = "";
  for (const r of rows) {
    const tr = document.createElement("tr");
    const cols = ["relation", "feature", "value", "zscore", "missing", "violation", "point", "station"];
    for (const c of cols) {
      const td = document.createElement("td");
      td.textContent = fmt(r[c]);
      tr.appendChild(td);
    }
    tbody.appendChild(tr);
  }
}

async function main() {
  const datalist = document.getElementById("cols");
  const featureInput = document.getElementById("feature");
  const pviInput = document.getElementById("pvi");
  const limitInput = document.getElementById("limit");
  const btnAnalyze = document.getElementById("btnAnalyze");
  const btnExport = document.getElementById("btnExport");

  // columns
  const cols = await fetchJSON("/api/columns");
  datalist.innerHTML = "";
  for (const c of cols.columns || []) {
    const opt = document.createElement("option");
    opt.value = c;
    datalist.appendChild(opt);
  }

  btnAnalyze.addEventListener("click", async () => {
    const feature = featureInput.value.trim();
    const pvi = pviInput.value.trim();
    const limitStr = limitInput.value.trim();
    const limit = limitStr === "" ? null : Number(limitStr);
    if (!feature) {
      alert("请输入异常测点列（Feature）");
      return;
    }
    btnAnalyze.disabled = true;
    try {
      const data = await fetchJSON("/api/graphrag/neighborhood", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ feature, pvi: pvi || null, limit }),
      });
      setCenter(data.center);
      setNeighbors(data.neighbors || []);
    } catch (e) {
      alert(`分析失败：${e.message}`);
    } finally {
      btnAnalyze.disabled = false;
    }
  });

  btnExport.addEventListener("click", async () => {
    btnExport.disabled = true;
    try {
      const data = await fetchJSON("/api/graphrag/export", { method: "POST" });
      // 下载两个文件
      if (data.nodes) window.open(`/api/graphrag/export/download?name=${encodeURIComponent(data.nodes)}`, "_blank");
      if (data.edges) window.open(`/api/graphrag/export/download?name=${encodeURIComponent(data.edges)}`, "_blank");
    } catch (e) {
      alert(`导出失败：${e.message}`);
    } finally {
      btnExport.disabled = false;
    }
  });
}

main().catch((e) => alert(`初始化失败：${e.message}`));
