const j = async (url, opt) => {
  const r = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...opt,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    // 终局拒收（409）不是忙线：把结构化回执作为错误抛出，供页面显式对读。
    const err = new Error(data.reason || data.原因码 || `请求失败 ${r.status}`);
    err.status = r.status;
    err.detail = data;
    throw err;
  }
  return data;
};

export const api = {
  health: () => j("/api/健康"),
  firmwares: () => j("/api/固件"),
  advanceVerify: (id) => j(`/api/固件/${id}/推进校验`, { method: "POST" }),
  boards: () => j("/api/板卡"),
  slots: () => j("/api/闪槽"),
  orders: () => j("/api/写闪单"),
  createOrder: (body) => j("/api/写闪单", { method: "POST", body: JSON.stringify(body) }),
  // outcome：成功=落成为完好；失败=半截脏双态回滚打回空。
  closeOrder: (id, outcome = "成功") =>
    j(`/api/写闪单/${id}/收口`, { method: "POST", body: JSON.stringify({ outcome }) }),
  boot: () => j("/api/启动链"),
  switchSlot: (body) => j("/api/启动链/切槽", { method: "POST", body: JSON.stringify(body) }),
  cutOrders: () => j("/api/启动链/切槽单"),
  setBootColor: (boardId, body) =>
    j(`/api/启动链/${boardId}/探针色`, { method: "POST", body: JSON.stringify(body) }),
  policy: () => j("/api/回退拨"),
  setPolicy: (body) => j("/api/回退拨", { method: "POST", body: JSON.stringify(body) }),
  align: () => j("/api/校验"),
  settings: () => j("/api/板规"),
  events: () => j("/api/事件"),
  // 写闪吃切裁决域
  collisions: () => j("/api/写切碰撞桶"),
  crossCheck: () => j("/api/写切裁决/对读"),
  arbPolicy: () => j("/api/写切裁决/口径"),
};
