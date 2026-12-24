const state = {
  invoices: [],
  activeIdx: -1,
  viewMode: "standard", // "standard" | "edit"
  geminiKey: localStorage.getItem("hd_gemini_key") || "",
};

const el = (id) => document.getElementById(id);

function fmtNum(v, decimals = null) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "0";
  const num = Number(v);
  if (decimals === 0) {
    return Math.round(num).toLocaleString("vi-VN");
  }
  if (decimals !== null) {
    return num.toLocaleString("vi-VN", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
  }
  return num.toLocaleString("vi-VN", { maximumFractionDigits: 4 });
}

function showToast(msg) {
  const t = el("toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => t.classList.add("hidden"), 3500);
}

async function uploadFiles(fileList) {
  const files = Array.from(fileList || []).filter(Boolean);
  if (!files.length) return;

  let successCount = 0;
  const errors = [];

  for (let i = 0; i < files.length; i++) {
    const f = files[i];
    showToast(`Đang xử lý ${i + 1}/${files.length}: ${f.name || "hóa đơn"}...`);

    const form = new FormData();
    form.append("files", f);
    if (state.geminiKey) form.append("gemini_api_key", state.geminiKey);

    try {
      const res = await fetch("/api/parse", { method: "POST", body: form });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || "Không thể đọc hóa đơn");
      }
      const parsed = await res.json();
      state.invoices.push(...parsed);
      if (state.activeIdx < 0 && state.invoices.length > 0) state.activeIdx = 0;
      else state.activeIdx = state.invoices.length - 1;
      successCount += parsed.length;
      renderAll();
    } catch (e) {
      errors.push(`${f.name || "file"}: ${e.message}`);
    }
  }

  if (errors.length > 0) {
    showToast(`Hoàn tất ${successCount}/${files.length} hóa đơn (${errors.length} lỗi).`);
    alert(`Một số file không xử lý được:\n\n- ${errors.join("\n- ")}`);
  } else if (successCount > 0) {
    showToast(`Đã chuẩn hóa ${successCount} hóa đơn!`);
  }
}

const MIME_TO_EXT = {
  "image/png": ".png",
  "image/jpeg": ".jpg",
  "image/jpg": ".jpg",
  "image/webp": ".webp",
  "image/bmp": ".bmp",
  "image/tiff": ".tif",
};

function normalizePastedFile(file, index = 0) {
  if (!file) return null;
  const mime = (file.type || "").toLowerCase();
  const extFromMime = MIME_TO_EXT[mime] || "";
  const rawName = (file.name || "").trim();
  const hasExt = /\.[a-z0-9]+$/i.test(rawName);
  const isGenericImageName = !rawName || /^image\.(png|jpe?g|webp|bmp|tiff?)$/i.test(rawName) || rawName === "blob";

  if (!isGenericImageName && hasExt) {
    return file;
  }

  const ext = extFromMime || (hasExt ? rawName.slice(rawName.lastIndexOf(".")) : ".png");
  const now = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
  const generatedName = `anh-dan-${stamp}-${index + 1}${ext}`;
  return new File([file], generatedName, { type: file.type || "image/png" });
}

function extractFilesFromClipboard(clipboardData) {
  if (!clipboardData) return [];
  const collected = [];

  if (clipboardData.items && clipboardData.items.length) {
    for (let i = 0; i < clipboardData.items.length; i++) {
      const item = clipboardData.items[i];
      if (item.kind === "file") {
        const f = item.getAsFile();
        if (f) collected.push(normalizePastedFile(f, collected.length));
      }
    }
  }

  if (!collected.length && clipboardData.files && clipboardData.files.length) {
    for (let i = 0; i < clipboardData.files.length; i++) {
      const f = clipboardData.files[i];
      if (f) collected.push(normalizePastedFile(f, collected.length));
    }
  }

  return collected.filter(Boolean);
}

async function scanFolder(folderPath, recursive) {
  showToast("Đang quét thư mục hóa đơn...");
  try {
    const res = await fetch("/api/parse-folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        folder_path: folderPath,
        gemini_api_key: state.geminiKey || null,
        recursive,
      }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "Lỗi quét thư mục");
    }
    const parsed = await res.json();
    state.invoices.push(...parsed);
    state.activeIdx = state.invoices.length - 1;
    el("folderModal").classList.add("hidden");
    renderAll();
    showToast(`Đã đọc ${parsed.length} hóa đơn từ thư mục!`);
  } catch (e) {
    alert(e.message);
  }
}

async function recalculateActive(recalcVat = true) {
  const inv = state.invoices[state.activeIdx];
  if (!inv) return;
  syncFormToModel(inv);

  const defaultTax = el("fDefaultTax").value || null;
  const res = await fetch("/api/normalize", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      invoice: inv,
      default_tax_rate: defaultTax,
      recalculate_vat: recalcVat,
    }),
  });
  if (res.ok) {
    state.invoices[state.activeIdx] = await res.json();
    renderAll();
    showToast("Đã tính lại thuế & đơn giá sau thuế.");
  }
}

function formatDateVn(dateStr) {
  const parts = String(dateStr || "").replace(/-/g, "/").split("/").map((p) => p.trim());
  if (parts.length === 3 && parts.every((p) => /^\d+$/.test(p))) {
    let d, m, y;
    if (parts[0].length === 4) {
      [y, m, d] = parts;
    } else {
      [d, m, y] = parts;
    }
    return `Ngày <i>(Date)</i> ${d.padStart(2, "0")} tháng <i>(month)</i> ${m.padStart(2, "0")} năm <i>(year)</i> ${y}`;
  }
  return `Ngày <i>(Date)</i>: ${escapeHtml(dateStr || "")}`;
}

function syncFormToModel(inv) {
  inv.seller.name = el("fSellerName").value;
  inv.seller.tax_code = el("fSellerTax").value;
  inv.seller.address = el("fSellerAddress").value;
  inv.serial = el("fSerial").value;
  inv.invoice_number = el("fNumber").value;
  inv.invoice_date = el("fDate").value;
  inv.cqt_code = el("fCqt").value;
  inv.buyer.name = el("fBuyerName").value;
  inv.buyer.tax_code = el("fBuyerTax").value;
  inv.buyer.address = el("fBuyerAddress").value;
  inv.buyer.payment_method = el("fPaymentMethod").value;
  inv.prices_include_vat = el("fPricesIncludeVat").checked;
}

function renderStandardInvoiceSheet(inv) {
  const sellerContacts = [];
  if (inv.seller.phone) sellerContacts.push(`Điện thoại <i>(Tel)</i>: ${escapeHtml(inv.seller.phone)}`);
  if (inv.seller.hotline) sellerContacts.push(`Hotline: ${escapeHtml(inv.seller.hotline)}`);
  if (inv.seller.email) sellerContacts.push(`Email: ${escapeHtml(inv.seller.email)}`);
  if (inv.seller.website) sellerContacts.push(`Website: ${escapeHtml(inv.seller.website)}`);

  const itemRowsHtml = (inv.items || []).length
    ? inv.items
        .map(
          (item) => `
      <tr>
        <td class="center">${item.stt}</td>
        <td class="left">${escapeHtml(item.name)}</td>
        <td class="center">${escapeHtml(item.lot_number)}</td>
        <td class="center">${escapeHtml(item.expiry_date)}</td>
        <td class="center">${escapeHtml(item.unit)}</td>
        <td class="right">${fmtNum(item.quantity)}</td>
        <td class="right">${fmtNum(item.unit_price, 2)}</td>
        <td class="right">${fmtNum(item.amount_before_tax, 0)}</td>
        <td class="center">${escapeHtml(item.tax_rate || "0%")}</td>
        <td class="right">${fmtNum(item.vat_amount, 0)}</td>
        <td class="right hl-after">${fmtNum(item.amount_after_tax, 0)}</td>
        <td class="right hl-unit-after">${fmtNum(item.unit_price_after_tax, 2)}</td>
      </tr>`
        )
        .join("")
    : `<tr><td colspan="12" class="center" style="padding:16px;color:#64748b;font-style:italic">Chưa có dòng hàng hóa. Bấm "+ Thêm / Sửa dòng" để nhập thủ công.</td></tr>`;

  const breakdownRowsHtml = (inv.tax_breakdown || [])
    .map(
      (brow) => `
      <tr>
        <td>${escapeHtml(brow.label)}</td>
        <td class="right">${fmtNum(brow.amount_before_tax, 0)}</td>
        <td class="right">${fmtNum(brow.vat_amount, 0)}</td>
        <td class="right">${fmtNum(brow.amount_after_tax, 0)}</td>
      </tr>`
    )
    .join("");

  const sigSignedHtml = inv.signed_by || inv.signed_date
    ? `<div class="inv-sig-signed">
         <div><b>Signature Valid</b></div>
         ${inv.signed_by ? `<div>Ký bởi: ${escapeHtml(inv.signed_by)}</div>` : ""}
         ${inv.signed_date ? `<div>Ký ngày: ${escapeHtml(inv.signed_date)}</div>` : ""}
       </div>`
    : "";

  const lookupHtml = inv.lookup_code || inv.lookup_url
    ? `<div class="inv-lookup-footer">
         ${inv.lookup_code ? `Mã tra cứu: <b>${escapeHtml(inv.lookup_code)}</b>` : ""}
         ${inv.lookup_code && inv.lookup_url ? " &nbsp;|&nbsp; " : ""}
         ${inv.lookup_url ? `Tra cứu tại: ${escapeHtml(inv.lookup_url)}` : ""}
       </div>`
    : "";

  el("standardInvoiceSheet").innerHTML = `
    <div class="inv-box">
      <div class="inv-seller-name">${escapeHtml(inv.seller.name || "ĐƠN VỊ BÁN HÀNG")}</div>
      <div>Mã số thuế <i>(Tax code)</i>: <b>${escapeHtml(inv.seller.tax_code)}</b></div>
      <div>Địa chỉ <i>(Address)</i>: ${escapeHtml(inv.seller.address)}</div>
      ${sellerContacts.length ? `<div>${sellerContacts.join(" &nbsp;|&nbsp; ")}</div>` : ""}
    </div>

    <div class="inv-title-row">
      <div class="inv-title-center">
        <h2>${escapeHtml(inv.title || "HÓA ĐƠN GIÁ TRỊ GIA TĂNG")}</h2>
        <div class="inv-subtitle">(Bản thể hiện của hóa đơn điện tử - Chuẩn hóa đầy đủ cột)</div>
        <div class="inv-date-line">${formatDateVn(inv.invoice_date)}</div>
        ${inv.cqt_code ? `<div class="inv-cqt-line">Mã CQT <i>(Code)</i>: ${escapeHtml(inv.cqt_code)}</div>` : ""}
      </div>
      <div class="inv-serial-box">
        <div>Ký hiệu <i>(Serial)</i>: <b>${escapeHtml(inv.serial)}</b></div>
        <div>Số <i>(No)</i>: <span class="inv-no-red">${escapeHtml(inv.invoice_number)}</span></div>
      </div>
    </div>

    <div class="inv-box">
      <div>Họ tên người mua hàng <i>(Buyer)</i>: ${escapeHtml(inv.buyer.buyer_person)}</div>
      <div>Tên đơn vị <i>(Company's name)</i>: <b>${escapeHtml(inv.buyer.name)}</b></div>
      <div>Địa chỉ <i>(Address)</i>: ${escapeHtml(inv.buyer.address)}</div>
      <div>
        Mã số thuế <i>(Tax code)</i>: <b>${escapeHtml(inv.buyer.tax_code)}</b>
        ${inv.buyer.payment_method ? `&nbsp;&nbsp;|&nbsp;&nbsp; Hình thức thanh toán <i>(Payment method)</i>: <b>${escapeHtml(inv.buyer.payment_method)}</b>` : ""}
      </div>
    </div>

    <table class="inv-paper-table">
      <thead>
        <tr class="h-main">
          <th style="width:34px">STT</th>
          <th style="min-width:170px">Tên hàng hóa, dịch vụ</th>
          <th style="width:62px">Số lô</th>
          <th style="width:74px">Hạn sử dụng</th>
          <th style="width:46px">ĐVT</th>
          <th style="width:58px">Số lượng</th>
          <th style="width:82px">Đơn giá<br/>(trước thuế)</th>
          <th style="width:94px">Tổng tiền<br/>trước thuế</th>
          <th style="width:56px">Thuế suất</th>
          <th style="width:84px">Tiền thuế<br/>GTGT</th>
          <th style="width:96px" class="hl-after">Tổng tiền<br/>sau thuế</th>
          <th style="width:88px" class="hl-unit-after">Đơn giá<br/>sau thuế<br/><small>(1 ĐVT)</small></th>
        </tr>
        <tr class="h-sub">
          <th>A</th>
          <th>B</th>
          <th>C</th>
          <th>D</th>
          <th>E</th>
          <th>1</th>
          <th>2</th>
          <th>3=1×2</th>
          <th>4</th>
          <th>5=3×4</th>
          <th>6=3+5</th>
          <th>7=6/1</th>
        </tr>
      </thead>
      <tbody>
        ${itemRowsHtml}
      </tbody>
    </table>

    <table class="inv-summary-table">
      <thead>
        <tr>
          <th style="text-align:left">Tổng hợp <i>(General)</i></th>
          <th style="width:120px">Tổng tiền trước thuế<br/><i>(Amount)</i></th>
          <th style="width:110px">Tiền thuế GTGT<br/><i>(VAT amount)</i></th>
          <th style="width:126px">Tổng tiền sau thuế<br/><i>(Total)</i></th>
        </tr>
      </thead>
      <tbody>
        ${breakdownRowsHtml}
        <tr class="inv-total-row">
          <td>Tổng cộng <i>(Total amount)</i></td>
          <td class="right">${fmtNum(inv.total_before_tax, 0)}</td>
          <td class="right">${fmtNum(inv.total_vat, 0)}</td>
          <td class="right">${fmtNum(inv.total_after_tax, 0)}</td>
        </tr>
        <tr class="inv-words-row">
          <td colspan="4">Số tiền viết bằng chữ <i>(Total amount in word)</i>: <b>${escapeHtml(inv.amount_in_words || "")}</b></td>
        </tr>
      </tbody>
    </table>

    <div class="inv-sig-row">
      <div>
        <div class="inv-sig-title">Người mua hàng (Buyer)</div>
        <div class="inv-sig-sub">(Ký, ghi rõ họ tên / Signature)</div>
      </div>
      <div>
        <div class="inv-sig-title">Người bán hàng (Seller)</div>
        <div class="inv-sig-sub">(Ký, ghi rõ họ tên / Signature)</div>
        ${sigSignedHtml}
      </div>
    </div>

    ${lookupHtml}
  `;
}

function renderAll() {
  el("invoiceCount").textContent = String(state.invoices.length);
  const hasAny = state.invoices.length > 0;
  el("btnExportExcel").disabled = !hasAny;
  el("btnExportPdf").disabled = !hasAny;

  renderSidebar();

  if (!hasAny || state.activeIdx < 0) {
    el("emptyState").classList.remove("hidden");
    el("editorView").classList.add("hidden");
    return;
  }

  el("emptyState").classList.add("hidden");
  el("editorView").classList.remove("hidden");
  renderEditor(state.invoices[state.activeIdx]);
}

function renderSidebar() {
  const box = el("invoiceList");
  if (!state.invoices.length) {
    box.innerHTML = `<div class="empty-hint">Chưa có hóa đơn nào được tải lên.</div>`;
    return;
  }
  box.innerHTML = "";
  state.invoices.forEach((inv, idx) => {
    const div = document.createElement("div");
    div.className = "inv-item" + (idx === state.activeIdx ? " active" : "");
    const title = inv.invoice_number
      ? `${inv.serial || ""} - ${inv.invoice_number}`
      : inv.source_filename || `Hóa đơn #${idx + 1}`;
    const badge =
      inv.warnings && inv.warnings.length
        ? `<span class="badge-warn">${inv.warnings.length} lưu ý</span>`
        : `<span class="badge-ok">Chuẩn</span>`;

    div.innerHTML = `
      <div class="inv-item-top">
        <span>${escapeHtml(title)}</span>
        ${badge}
      </div>
      <div class="inv-item-seller">${escapeHtml(inv.seller.name || inv.source_filename)}</div>
      <div class="inv-item-bottom">
        <span>${escapeHtml(inv.invoice_date || "")} (${inv.items.length} dòng)</span>
        <span class="inv-item-total">${fmtNum(inv.total_after_tax, 0)} đ</span>
      </div>
    `;
    div.onclick = () => {
      state.activeIdx = idx;
      renderAll();
    };
    box.appendChild(div);
  });
}

function renderEditor(inv) {
  el("badgeSource").textContent = inv.source_type || "PDF";
  el("badgeFilename").textContent = inv.source_filename || "Hóa đơn";

  const warnBox = el("warningBox");
  if (inv.warnings && inv.warnings.length) {
    warnBox.classList.remove("hidden");
    warnBox.innerHTML = inv.warnings.map((w) => `<div>• ${escapeHtml(w)}</div>`).join("");
  } else {
    warnBox.classList.add("hidden");
  }

  // Preview
  const prevPane = el("previewPane");
  const prevContent = el("previewContent");
  if (!el("chkTogglePreview").checked) {
    prevPane.classList.add("hidden");
  } else {
    prevPane.classList.remove("hidden");
    if (inv.preview_image_base64) {
      prevContent.innerHTML = `<img src="data:image/png;base64,${inv.preview_image_base64}" alt="Preview" />`;
    } else {
      prevContent.innerHTML = `<div class="empty-hint">File XML hoặc chưa có ảnh xem trước.</div>`;
    }
  }

  // Meta
  el("fSellerName").value = inv.seller.name || "";
  el("fSellerTax").value = inv.seller.tax_code || "";
  el("fSellerAddress").value = inv.seller.address || "";
  el("fSerial").value = inv.serial || "";
  el("fNumber").value = inv.invoice_number || "";
  el("fDate").value = inv.invoice_date || "";
  el("fCqt").value = inv.cqt_code || "";
  el("fBuyerName").value = inv.buyer.name || "";
  el("fBuyerTax").value = inv.buyer.tax_code || "";
  el("fBuyerAddress").value = inv.buyer.address || "";
  el("fPaymentMethod").value = inv.buyer.payment_method || "";
  el("fPricesIncludeVat").checked = !!inv.prices_include_vat;

  // Toggle Standard View vs Edit View
  const isStd = state.viewMode === "standard";
  el("btnViewStandard").classList.toggle("active", isStd);
  el("btnViewEdit").classList.toggle("active", !isStd);
  el("standardInvoiceWrap").classList.toggle("hidden", !isStd);
  el("editModeWrap").classList.toggle("hidden", isStd);
  renderStandardInvoiceSheet(inv);

  // Items
  const tbody = el("itemsBody");
  tbody.innerHTML = "";
  inv.items.forEach((item, rIdx) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><input class="center" type="number" value="${item.stt}" data-k="stt" /></td>
      <td><input type="text" value="${escapeAttr(item.name)}" data-k="name" /></td>
      <td><input class="center" type="text" value="${escapeAttr(item.lot_number)}" data-k="lot_number" /></td>
      <td><input class="center" type="text" value="${escapeAttr(item.expiry_date)}" data-k="expiry_date" /></td>
      <td><input class="center" type="text" value="${escapeAttr(item.unit)}" data-k="unit" /></td>
      <td><input class="num" type="number" step="any" value="${item.quantity}" data-k="quantity" /></td>
      <td><input class="num" type="number" step="any" value="${item.unit_price}" data-k="unit_price" /></td>
      <td><input class="num" type="number" step="any" value="${item.amount_before_tax}" data-k="amount_before_tax" /></td>
      <td>
        <select data-k="tax_rate">
          ${["KCT", "0%", "5%", "8%", "10%"]
            .map(
              (r) =>
                `<option value="${r}" ${item.tax_rate === r ? "selected" : ""}>${r}</option>`
            )
            .join("")}
        </select>
      </td>
      <td><input class="num" type="number" step="any" value="${item.vat_amount}" data-k="vat_amount" /></td>
      <td class="col-after"><input class="num" type="number" step="any" value="${item.amount_after_tax}" data-k="amount_after_tax" /></td>
      <td class="col-highlight"><input class="num" type="text" readonly value="${fmtNum(item.unit_price_after_tax, 2)}" /></td>
      <td style="text-align:center"><button class="btn-del-row" title="Xóa dòng">&times;</button></td>
    `;

    tr.querySelectorAll("input[data-k], select[data-k]").forEach((inp) => {
      inp.addEventListener("change", () => {
        const key = inp.dataset.k;
        const numericKeys = new Set([
          "stt",
          "quantity",
          "unit_price",
          "amount_before_tax",
          "vat_amount",
          "amount_after_tax",
        ]);
        item[key] = numericKeys.has(key) ? Number(inp.value || 0) : inp.value;

        // Update amounts depending on whether source prices include VAT
        if (inv.prices_include_vat) {
          if (key === "quantity" || key === "unit_price") {
            item.amount_after_tax = Math.round(item.quantity * item.unit_price);
            item.vat_amount = 0;
            item.amount_before_tax = 0;
            recalculateActive(true);
          } else if (key === "tax_rate") {
            item.vat_amount = 0;
            item.amount_before_tax = 0;
            recalculateActive(true);
          } else if (key === "amount_after_tax") {
            recalculateActive(true);
          } else if (key === "amount_before_tax" || key === "vat_amount") {
            item.amount_after_tax = item.amount_before_tax + item.vat_amount;
            recalculateActive(false);
          } else if (key === "name" && !item.tax_rate) {
            item.tax_rate = defaultTaxRateForName(item.name);
            recalculateActive(true);
          }
        } else {
          // If quantity or unit_price changed, clear amount_before_tax if user didn't edit it directly
          if (key === "quantity" || key === "unit_price") {
            item.amount_before_tax = Math.round(item.quantity * item.unit_price);
            item.vat_amount = 0;
            item.amount_after_tax = 0;
            recalculateActive(true);
          } else if (key === "amount_before_tax" || key === "tax_rate") {
            item.vat_amount = 0;
            item.amount_after_tax = 0;
            recalculateActive(true);
          } else if (key === "vat_amount") {
            item.amount_after_tax = item.amount_before_tax + item.vat_amount;
            recalculateActive(false);
          } else if (key === "amount_after_tax") {
            item.vat_amount = item.amount_after_tax - item.amount_before_tax;
            recalculateActive(false);
          }
        }
      });
    });

    tr.querySelector(".btn-del-row").addEventListener("click", () => {
      inv.items.splice(rIdx, 1);
      recalculateActive(false);
    });

    tbody.appendChild(tr);
  });

  // Summary
  const sBody = el("summaryBody");
  sBody.innerHTML = "";
  (inv.tax_breakdown || []).forEach((row) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td>${escapeHtml(row.label)}</td>
      <td class="num">${fmtNum(row.amount_before_tax, 0)}</td>
      <td class="num">${fmtNum(row.vat_amount, 0)}</td>
      <td class="num">${fmtNum(row.amount_after_tax, 0)}</td>
    `;
    sBody.appendChild(tr);
  });
  const trTotal = document.createElement("tr");
  trTotal.className = "total-row";
  trTotal.innerHTML = `
    <td>Tổng cộng (Total amount)</td>
    <td class="num">${fmtNum(inv.total_before_tax, 0)}</td>
    <td class="num">${fmtNum(inv.total_vat, 0)}</td>
    <td class="num">${fmtNum(inv.total_after_tax, 0)}</td>
  `;
  sBody.appendChild(trTotal);
  el("amountWords").textContent = inv.amount_in_words || "";
}

async function downloadExport(endpoint, invoicesToExport, defaultName) {
  if (!invoicesToExport.length) return;
  if (state.activeIdx >= 0 && state.invoices[state.activeIdx]) {
    syncFormToModel(state.invoices[state.activeIdx]);
  }
  showToast("Đang tạo file xuất...");
  const res = await fetch(endpoint, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ invoices: invoicesToExport }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    alert(err.detail || "Lỗi xuất file");
    return;
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = defaultName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  showToast(`Đã tải xuống ${defaultName}`);
}

function defaultTaxRateForName(name) {
  return /tròng\s*kính|trong\s*kinh/i.test(String(name || "")) ? "5%" : "8%";
}

function escapeHtml(s) {
  return String(s || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}
function escapeAttr(s) {
  return escapeHtml(s).replace(/"/g, "&quot;");
}

// Event bindings
el("btnBrowseFiles").onclick = () => el("fileInput").click();
el("fileInput").onchange = (e) => {
  uploadFiles(e.target.files);
  e.target.value = "";
};

el("btnPasteImages").onclick = async () => {
  if (!navigator.clipboard || !navigator.clipboard.read) {
    showToast("Trình duyệt không hỗ trợ nút dán trực tiếp. Hãy bấm Ctrl+V.");
    return;
  }
  try {
    const items = await navigator.clipboard.read();
    const pastedFiles = [];
    for (const item of items) {
      const imageType = item.types.find((t) => t.startsWith("image/"));
      if (!imageType) continue;
      const blob = await item.getType(imageType);
      const file = normalizePastedFile(
        new File([blob], "image.png", { type: imageType }),
        pastedFiles.length
      );
      if (file) pastedFiles.push(file);
    }
    if (!pastedFiles.length) {
      showToast("Clipboard chưa có ảnh. Hãy copy ảnh rồi bấm Dán hoặc Ctrl+V.");
      return;
    }
    uploadFiles(pastedFiles);
  } catch (err) {
    showToast("Không đọc được clipboard. Hãy bấm Ctrl+V trực tiếp trên trang.");
  }
};

async function parsePastedTable(html, text) {
  showToast("Đang đọc bảng sản phẩm vừa dán...");
  try {
    const res = await fetch("/api/parse-text", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ html: html || "", text: text || "" }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "Không đọc được bảng vừa dán");
    }
    const inv = await res.json();
    state.invoices.push(inv);
    state.activeIdx = state.invoices.length - 1;
    renderAll();
    if (inv.items && inv.items.length) {
      showToast(`Đã nhận ${inv.items.length} dòng sản phẩm tức thì!`);
    } else {
      showToast("Chưa nhận diện được dòng hàng hóa từ dữ liệu dán.");
    }
  } catch (e) {
    alert(e.message);
  }
}

document.addEventListener("paste", (e) => {
  const files = extractFilesFromClipboard(e.clipboardData);
  if (files.length) {
    e.preventDefault();
    uploadFiles(files);
    return;
  }

  // If not typing inside an input/textarea, allow pasting HTML table or tab-separated text from Sapo/Excel
  const activeTag = (document.activeElement && document.activeElement.tagName) || "";
  if (activeTag === "INPUT" || activeTag === "TEXTAREA" || activeTag === "SELECT") {
    return;
  }
  const html = e.clipboardData ? e.clipboardData.getData("text/html") : "";
  const text = e.clipboardData ? e.clipboardData.getData("text/plain") : "";
  if ((html && /<table/i.test(html)) || (text && text.includes("\t"))) {
    e.preventDefault();
    parsePastedTable(html, text);
  }
});

const dz = el("dropZone");
dz.addEventListener("dragover", (e) => {
  e.preventDefault();
  dz.classList.add("dragover");
});
dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
dz.addEventListener("drop", (e) => {
  e.preventDefault();
  dz.classList.remove("dragover");
  uploadFiles(e.dataTransfer.files);
});

el("btnClearAll").onclick = () => {
  state.invoices = [];
  state.activeIdx = -1;
  renderAll();
};

el("btnViewStandard").onclick = () => {
  const inv = state.invoices[state.activeIdx];
  if (inv && state.viewMode === "edit") syncFormToModel(inv);
  state.viewMode = "standard";
  renderAll();
};
el("btnViewEdit").onclick = () => {
  state.viewMode = "edit";
  renderAll();
};
el("btnQuickAddRow").onclick = () => {
  state.viewMode = "edit";
  el("btnAddRow").click();
};

el("chkTogglePreview").onchange = () => renderAll();
el("btnRecalc").onclick = () => recalculateActive(true);
el("fDefaultTax").onchange = () => recalculateActive(true);
el("fPricesIncludeVat").onchange = () => recalculateActive(true);

el("btnAddRow").onclick = () => {
  const inv = state.invoices[state.activeIdx];
  if (!inv) return;
  inv.items.push({
    stt: inv.items.length + 1,
    name: "Mặt hàng mới",
    lot_number: "",
    expiry_date: "",
    unit: "",
    quantity: 1,
    unit_price: 0,
    amount_before_tax: 0,
    tax_rate: defaultTaxRateForName("Mặt hàng mới"),
    vat_amount: 0,
    amount_after_tax: 0,
    unit_price_after_tax: 0,
  });
  renderAll();
};

el("btnExportExcel").onclick = () =>
  downloadExport("/api/export/excel", state.invoices, "hoa-don-chuan-tong-hop.xlsx");
el("btnExportPdf").onclick = () =>
  downloadExport("/api/export/pdf", state.invoices, "hoa-don-chuan.pdf");
el("btnExportSinglePdf").onclick = () => {
  const inv = state.invoices[state.activeIdx];
  if (!inv) return;
  const name = `hoa-don-${inv.invoice_number || "chuan"}.pdf`;
  downloadExport("/api/export/pdf", [inv], name);
};

// Modals
el("btnOpenFolderModal").onclick = () => el("folderModal").classList.remove("hidden");
el("btnCancelFolder").onclick = () => el("folderModal").classList.add("hidden");
el("btnSubmitFolder").onclick = () => {
  const p = el("inputFolderPath").value.trim();
  if (p) scanFolder(p, el("chkFolderRecursive").checked);
};

el("btnOpenAiModal").onclick = () => {
  el("inputGeminiKey").value = state.geminiKey;
  el("aiModal").classList.remove("hidden");
};
el("btnCancelAi").onclick = () => el("aiModal").classList.add("hidden");
el("btnSaveAi").onclick = () => {
  state.geminiKey = el("inputGeminiKey").value.trim();
  localStorage.setItem("hd_gemini_key", state.geminiKey);
  el("aiModal").classList.add("hidden");
  showToast("Đã lưu Gemini API Key.");
};

renderAll();
