(function () {
    "use strict";

    var cfg = window.__ADVISOR_CFG__ || { basePath: "/emotion", defaultDate: "" };
    var basePath = cfg.basePath || "";
    var addForm = document.getElementById("add-position-form");
    var toggleBtn = document.getElementById("btn-toggle-add");
    var cancelBtn = document.getElementById("btn-cancel-add");
    var toastEl = document.getElementById("advisor-toast");

    function showToast(msg, isError) {
        if (!toastEl) return;
        toastEl.textContent = msg;
        toastEl.className = "advisor-toast " + (isError ? "is-error" : "is-ok");
        toastEl.style.display = "block";
        setTimeout(function () {
            toastEl.style.display = "none";
        }, 3600);
    }

    function postJson(path, payload) {
        return fetch(basePath + path, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
        }).then(function (resp) {
            return resp.json().then(function (data) {
                if (!resp.ok || data.ok === false) {
                    throw new Error(data.error || ("请求失败：" + resp.status));
                }
                return data;
            });
        });
    }

    function toggleAddForm(show) {
        if (!addForm) return;
        addForm.style.display = show ? "block" : "none";
        if (show) {
            var codeInput = document.getElementById("pos-code");
            if (codeInput) codeInput.focus();
        }
    }

    if (toggleBtn) {
        toggleBtn.addEventListener("click", function () {
            toggleAddForm(addForm && addForm.style.display === "none");
        });
    }
    if (cancelBtn) {
        cancelBtn.addEventListener("click", function () {
            toggleAddForm(false);
        });
    }

    if (addForm) {
        addForm.addEventListener("submit", function (evt) {
            evt.preventDefault();
            var payload = {
                code: (document.getElementById("pos-code").value || "").trim(),
                entry_price: Number(document.getElementById("pos-price").value),
                shares: Number(document.getElementById("pos-shares").value),
                entry_date: (document.getElementById("pos-date").value || "").trim() || cfg.defaultDate,
                note: (document.getElementById("pos-note").value || "").trim(),
            };
            postJson("/api/positions", payload)
                .then(function () {
                    showToast("已保存持仓，正在刷新…", false);
                    setTimeout(function () { window.location.reload(); }, 300);
                })
                .catch(function (err) {
                    showToast("保存失败：" + err.message, true);
                });
        });
    }

    window.prefillBuy = function (code, closePrice) {
        toggleAddForm(true);
        var codeInput = document.getElementById("pos-code");
        var priceInput = document.getElementById("pos-price");
        var sharesInput = document.getElementById("pos-shares");
        var dateInput = document.getElementById("pos-date");
        if (codeInput) codeInput.value = code || "";
        if (priceInput && closePrice) priceInput.value = closePrice;
        if (dateInput && !dateInput.value) dateInput.value = cfg.defaultDate || "";
        if (sharesInput && !sharesInput.value) sharesInput.value = "100";
        if (addForm) addForm.scrollIntoView({ behavior: "smooth", block: "center" });
    };

    window.openEditPosition = function (btn) {
        var card = btn.closest(".advisor-item");
        if (!card) return;
        var pid = Number(card.dataset.posId);
        var newPrice = window.prompt("修改成本价（元）", card.dataset.cost || "");
        if (newPrice === null) return;
        var newShares = window.prompt("修改股数", card.dataset.shares || "");
        if (newShares === null) return;
        var newNote = window.prompt("修改备注（可留空）", card.dataset.note || "");
        if (newNote === null) return;
        postJson("/api/positions/update", {
            id: pid,
            entry_price: Number(newPrice),
            shares: Number(newShares),
            note: newNote.trim(),
        })
            .then(function () {
                showToast("已更新持仓，正在刷新…", false);
                setTimeout(function () { window.location.reload(); }, 300);
            })
            .catch(function (err) {
                showToast("更新失败：" + err.message, true);
            });
    };

    window.closePosition = function (btn) {
        var card = btn.closest(".advisor-item");
        if (!card) return;
        var pid = Number(card.dataset.posId);
        var code = card.dataset.code || "";
        var defPrice = card.dataset.price || card.dataset.cost || "";
        var sellPrice = window.prompt("标记卖出 " + code + "，成交价（元）", defPrice);
        if (sellPrice === null) return;
        var payload = { id: pid, closed_date: cfg.defaultDate || undefined };
        if (sellPrice.trim() !== "") payload.close_price = Number(sellPrice);
        postJson("/api/positions/close", payload)
            .then(function () {
                showToast("已标记卖出，正在刷新…", false);
                setTimeout(function () { window.location.reload(); }, 300);
            })
            .catch(function (err) {
                showToast("操作失败：" + err.message, true);
            });
    };

    window.deletePosition = function (btn) {
        var card = btn.closest(".advisor-item");
        if (!card) return;
        var pid = Number(card.dataset.posId);
        var code = card.dataset.code || "";
        if (!window.confirm("确定删除持仓 " + code + " 的记录吗？此操作不可撤销。")) return;
        postJson("/api/positions/delete", { id: pid })
            .then(function () {
                showToast("已删除记录，正在刷新…", false);
                setTimeout(function () { window.location.reload(); }, 300);
            })
            .catch(function (err) {
                showToast("删除失败：" + err.message, true);
            });
    };
})();
