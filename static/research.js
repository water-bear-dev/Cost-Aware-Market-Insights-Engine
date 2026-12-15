/* Deep Research Agent UI controller */
(function () {
    const ALL_SOURCES = ["ddg_news", "ddg_web", "financials", "sec", "asx"];
    let initialized = false;
    let currentPlan = null;
    let activeSession = null;
    let isRunning = false;

    function escapeHtml(text) {
        return String(text || "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function renderMarkdown(md) {
        const lines = String(md || "").split("\n");
        const out = [];
        let inList = false;
        let inTable = false;

        function formatInline(raw) {
            let s = escapeHtml(raw);
            s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
            s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
            s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
            s = s.replace(/\[(\d+)\]/g, '<span class="dr-cite">[$1]</span>');
            return s;
        }

        function closeBlocks() {
            if (inList) {
                out.push("</ul>");
                inList = false;
            }
            if (inTable) {
                out.push("</tbody></table>");
                inTable = false;
            }
        }

        for (let i = 0; i < lines.length; i++) {
            const trimmed = lines[i].trim();
            if (!trimmed) {
                closeBlocks();
                continue;
            }
            if (trimmed.startsWith("### ")) {
                closeBlocks();
                out.push("<h3>" + formatInline(trimmed.slice(4)) + "</h3>");
            } else if (trimmed.startsWith("## ")) {
                closeBlocks();
                out.push("<h2>" + formatInline(trimmed.slice(3)) + "</h2>");
            } else if (trimmed.startsWith("# ")) {
                closeBlocks();
                out.push("<h1>" + formatInline(trimmed.slice(2)) + "</h1>");
            } else if (trimmed.startsWith("|") && trimmed.endsWith("|")) {
                if (inList) {
                    out.push("</ul>");
                    inList = false;
                }
                const cells = trimmed.slice(1, -1).split("|").map((c) => c.trim());
                if (cells.every((c) => /^[-:]+$/.test(c))) {
                    continue;
                }
                if (!inTable) {
                    inTable = true;
                    out.push("<table><thead><tr>" + cells.map((c) => "<th>" + formatInline(c) + "</th>").join("") + "</tr></thead><tbody>");
                } else {
                    out.push("<tr>" + cells.map((c) => "<td>" + formatInline(c) + "</td>").join("") + "</tr>");
                }
            } else if (/^[-*]\s+/.test(trimmed)) {
                if (inTable) {
                    out.push("</tbody></table>");
                    inTable = false;
                }
                if (!inList) {
                    inList = true;
                    out.push("<ul>");
                }
                out.push("<li>" + formatInline(trimmed.replace(/^[-*]\s+/, "")) + "</li>");
            } else {
                closeBlocks();
                out.push("<p>" + formatInline(trimmed) + "</p>");
            }
        }
        closeBlocks();
        return out.join("\n");
    }

    function parseTickersInput() {
        const raw = document.getElementById("dr-tickers-input")?.value || "";
        return raw
            .split(",")
            .map((t) => t.trim().toUpperCase())
            .filter(Boolean);
    }

    function renderPlanEditor() {
        const card = document.getElementById("dr-plan-card");
        const titleInput = document.getElementById("dr-plan-title-input");
        const container = document.getElementById("dr-plan-steps");
        if (!card || !container || !currentPlan) return;

        card.style.display = "block";
        if (titleInput) titleInput.value = currentPlan.title || "";
        container.innerHTML = "";

        currentPlan.steps.forEach((step, idx) => {
            const row = document.createElement("div");
            row.className = "dr-plan-step";

            const top = document.createElement("div");
            top.style.display = "flex";
            top.style.gap = "0.5rem";
            top.style.alignItems = "center";

            const qInput = document.createElement("input");
            qInput.type = "text";
            qInput.className = "glass-input";
            qInput.value = step.question;
            qInput.style.flex = "1";
            qInput.addEventListener("input", (e) => {
                currentPlan.steps[idx].question = e.target.value;
                currentPlan.steps[idx].query = e.target.value;
            });

            const delBtn = document.createElement("button");
            delBtn.className = "glass-btn";
            delBtn.textContent = "✕";
            delBtn.style.padding = "0.35rem 0.6rem";
            delBtn.addEventListener("click", () => {
                currentPlan.steps.splice(idx, 1);
                renderPlanEditor();
            });

            top.appendChild(qInput);
            top.appendChild(delBtn);
            row.appendChild(top);

            const srcRow = document.createElement("div");
            srcRow.className = "dr-plan-step-sources";
            ALL_SOURCES.forEach((src) => {
                const lbl = document.createElement("label");
                const cb = document.createElement("input");
                cb.type = "checkbox";
                cb.checked = (step.sources || []).includes(src);
                cb.addEventListener("change", () => {
                    const set = new Set(currentPlan.steps[idx].sources || []);
                    if (cb.checked) set.add(src);
                    else set.delete(src);
                    currentPlan.steps[idx].sources = Array.from(set);
                });
                lbl.appendChild(cb);
                lbl.appendChild(document.createTextNode(src));
                srcRow.appendChild(lbl);
            });
            row.appendChild(srcRow);
            container.appendChild(row);
        });
    }

    function addSourceChip(source) {
        const chips = document.getElementById("dr-sources-chips");
        if (!chips || !source || !source.url) return;
        const a = document.createElement("a");
        a.className = "dr-source-chip";
        a.href = source.url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.title = source.title + " (" + source.source_type + ")";
        a.textContent = "[" + source.id + "] " + source.title;
        chips.appendChild(a);
    }

    function renderSessionReport(session) {
        activeSession = session;
        const panel = document.getElementById("dr-report-panel");
        const titleEl = document.getElementById("dr-report-title");
        const metaEl = document.getElementById("dr-report-meta");
        const bodyEl = document.getElementById("dr-report-body");
        const threadEl = document.getElementById("dr-followup-thread");
        if (!panel || !bodyEl) return;

        panel.style.display = "block";
        if (titleEl) titleEl.textContent = session.title || "Research Report";
        if (metaEl) {
            const totalTok = (session.total_input_tokens || 0) + (session.total_output_tokens || 0);
            metaEl.textContent =
                (session.model_used || "model") +
                " · " +
                (session.sources ? session.sources.length : 0) +
                " sources · " +
                totalTok +
                " tokens · $" +
                Number(session.estimated_cost_usd || 0).toFixed(4);
        }
        bodyEl.innerHTML = renderMarkdown(session.report_markdown || "");

        if (threadEl) {
            threadEl.innerHTML = "";
            (session.followups || []).forEach((turn) => {
                const div = document.createElement("div");
                div.className = "dr-followup-turn";
                div.innerHTML =
                    "<div><strong>Q:</strong> " +
                    escapeHtml(turn.question) +
                    "</div><div style='margin-top:0.4rem;'>" +
                    renderMarkdown(turn.answer) +
                    "</div>";
                threadEl.appendChild(div);
            });
        }
    }

    async function loadReportsList() {
        const listEl = document.getElementById("dr-reports-list");
        if (!listEl) return;
        try {
            const res = await fetch("/api/v1/research/reports");
            if (!res.ok) return;
            const payload = await res.json();
            const reports = payload.reports || [];
            if (!reports.length) {
                listEl.innerHTML = '<p style="font-size: 0.78rem; color: var(--text-secondary);">No saved reports yet.</p>';
                return;
            }
            listEl.innerHTML = "";
            reports.forEach((rep) => {
                const item = document.createElement("div");
                item.className = "dr-report-item" + (activeSession && activeSession.session_id === rep.session_id ? " active" : "");

                const info = document.createElement("div");
                info.style.flex = "1";
                info.style.minWidth = "0";
                info.innerHTML =
                    '<div style="font-size:0.8rem;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">' +
                    escapeHtml(rep.title) +
                    '</div><div style="font-size:0.7rem;color:var(--text-secondary);">' +
                    rep.source_count +
                    " sources · $" +
                    Number(rep.estimated_cost_usd || 0).toFixed(4) +
                    "</div>";
                info.addEventListener("click", () => openSavedReport(rep.session_id));

                const del = document.createElement("button");
                del.className = "glass-btn";
                del.textContent = "✕";
                del.style.padding = "0.2rem 0.45rem";
                del.style.fontSize = "0.7rem";
                del.addEventListener("click", async (e) => {
                    e.stopPropagation();
                    await fetch("/api/v1/research/reports/" + encodeURIComponent(rep.session_id), { method: "DELETE" });
                    if (activeSession && activeSession.session_id === rep.session_id) {
                        activeSession = null;
                        const rp = document.getElementById("dr-report-panel");
                        if (rp) rp.style.display = "none";
                    }
                    loadReportsList();
                });

                item.appendChild(info);
                item.appendChild(del);
                listEl.appendChild(item);
            });
        } catch (err) {
            console.error("Failed to load research reports", err);
        }
    }

    async function openSavedReport(sessionId) {
        try {
            const res = await fetch("/api/v1/research/reports/" + encodeURIComponent(sessionId));
            if (!res.ok) return;
            const session = await res.json();
            currentPlan = session.plan || null;
            if (currentPlan) renderPlanEditor();
            const chips = document.getElementById("dr-sources-chips");
            const prog = document.getElementById("dr-progress-panel");
            if (prog) prog.style.display = "block";
            if (chips) {
                chips.innerHTML = "";
                (session.sources || []).forEach(addSourceChip);
            }
            renderSessionReport(session);
            loadReportsList();
        } catch (err) {
            console.error("Failed to load saved report", err);
        }
    }

    async function handleGeneratePlan() {
        const query = (document.getElementById("dr-query-input")?.value || "").trim();
        if (!query || isRunning) return;

        const btn = document.getElementById("dr-generate-plan-btn");
        if (btn) {
            btn.disabled = true;
            btn.textContent = "Planning...";
        }
        try {
            const body = {
                query: query,
                tickers: parseTickersInput(),
                max_steps: Number(document.getElementById("dr-max-steps-input")?.value || 4),
                budget_usd: Number(document.getElementById("dr-budget-input")?.value || 0.5),
                provider: document.getElementById("dr-provider-select")?.value || null,
            };
            const res = await fetch("/api/v1/research/plan", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(body),
            });
            if (!res.ok) throw new Error("Plan request failed: " + res.status);
            currentPlan = await res.json();
            renderPlanEditor();
        } catch (err) {
            alert("Failed to generate plan: " + err.message);
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.textContent = "Generate Plan";
            }
        }
    }

    async function handleExecutePlan() {
        if (!currentPlan || !currentPlan.steps.length || isRunning) return;
        const titleInput = document.getElementById("dr-plan-title-input");
        if (titleInput) currentPlan.title = titleInput.value.trim() || currentPlan.title;

        isRunning = true;
        const runBtn = document.getElementById("dr-approve-run-btn");
        if (runBtn) {
            runBtn.disabled = true;
            runBtn.textContent = "Running...";
        }

        const progPanel = document.getElementById("dr-progress-panel");
        const stepsEl = document.getElementById("dr-progress-steps");
        const chipsEl = document.getElementById("dr-sources-chips");
        const statusBadge = document.getElementById("dr-progress-status");
        const costBadge = document.getElementById("dr-cost-badge");
        const fillEl = document.getElementById("dr-progress-bar-fill");
        const reportPanel = document.getElementById("dr-report-panel");

        if (progPanel) progPanel.style.display = "block";
        if (reportPanel) reportPanel.style.display = "none";
        if (stepsEl) stepsEl.innerHTML = "";
        if (chipsEl) chipsEl.innerHTML = "";
        if (statusBadge) statusBadge.textContent = "Starting...";
        if (costBadge) costBadge.textContent = "0 tokens · $0.0000";
        if (fillEl) fillEl.style.width = "5%";

        let totalSteps = currentPlan.steps.length;
        let completedSteps = 0;

        try {
            const res = await fetch("/api/v1/research/execute", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ plan: currentPlan }),
            });
            if (!res.ok || !res.body) throw new Error("Execution failed: " + res.status);

            const reader = res.body.getReader();
            const decoder = new TextDecoder();
            let buffer = "";

            while (true) {
                const chunk = await reader.read();
                if (chunk.done) break;
                buffer += decoder.decode(chunk.value, { stream: true });
                const frames = buffer.split("\n\n");
                buffer = frames.pop() || "";

                for (const frame of frames) {
                    const line = frame.split("\n").find((l) => l.startsWith("data: "));
                    if (!line) continue;
                    const evt = JSON.parse(line.slice(6));

                    if (evt.event === "start") {
                        totalSteps = evt.total_steps || totalSteps;
                        if (statusBadge) statusBadge.textContent = "Executing 0/" + totalSteps;
                    } else if (evt.event === "step_start" && stepsEl) {
                        const row = document.createElement("div");
                        row.className = "dr-progress-item";
                        row.id = "dr-prog-" + evt.step_id;
                        row.innerHTML = "⏳ <strong>" + escapeHtml(evt.question) + "</strong>";
                        stepsEl.appendChild(row);
                    } else if (evt.event === "source_found") {
                        addSourceChip(evt.source);
                    } else if (evt.event === "step_complete") {
                        completedSteps += 1;
                        const row = document.getElementById("dr-prog-" + evt.step_id);
                        if (row) {
                            row.innerHTML = "✅ <strong>" + escapeHtml(row.textContent.replace(/^⏳\s*/, "")) + "</strong>";
                        }
                        if (statusBadge) statusBadge.textContent = "Executing " + completedSteps + "/" + totalSteps;
                        if (costBadge) {
                            costBadge.textContent = (evt.tokens || 0) + " tokens · $" + Number(evt.cost_usd || 0).toFixed(4);
                        }
                        if (fillEl) {
                            const pct = Math.min(85, Math.round((completedSteps / Math.max(1, totalSteps)) * 85));
                            fillEl.style.width = pct + "%";
                        }
                    } else if (evt.event === "budget_warning" && stepsEl) {
                        const warn = document.createElement("div");
                        warn.className = "dr-progress-item";
                        warn.textContent = "⚠️ " + evt.message;
                        stepsEl.appendChild(warn);
                    } else if (evt.event === "synthesizing") {
                        if (statusBadge) statusBadge.textContent = "Synthesizing report...";
                        if (fillEl) fillEl.style.width = "92%";
                    } else if (evt.event === "complete") {
                        if (statusBadge) statusBadge.textContent = "Completed";
                        if (fillEl) fillEl.style.width = "100%";
                        renderSessionReport(evt.session);
                        loadReportsList();
                    } else if (evt.event === "error") {
                        if (statusBadge) statusBadge.textContent = "Error";
                        alert("Research execution error: " + evt.message);
                    }
                }
            }
        } catch (err) {
            if (statusBadge) statusBadge.textContent = "Error";
            alert("Research execution failed: " + err.message);
        } finally {
            isRunning = false;
            if (runBtn) {
                runBtn.disabled = false;
                runBtn.textContent = "Approve & Run Research";
            }
        }
    }

    async function handleSendFollowup() {
        if (!activeSession) return;
        const input = document.getElementById("dr-followup-input");
        const question = (input?.value || "").trim();
        if (!question) return;

        const btn = document.getElementById("dr-followup-send-btn");
        if (btn) btn.disabled = true;
        try {
            const res = await fetch("/api/v1/research/" + encodeURIComponent(activeSession.session_id) + "/followup", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    question: question,
                    provider: document.getElementById("dr-provider-select")?.value || null,
                }),
            });
            if (!res.ok) throw new Error("Follow-up failed: " + res.status);
            const data = await res.json();
            activeSession.followups = activeSession.followups || [];
            activeSession.followups.push({
                question: data.question,
                answer: data.answer,
                timestamp: new Date().toISOString(),
            });
            activeSession.estimated_cost_usd = data.total_cost_usd;
            if (input) input.value = "";
            renderSessionReport(activeSession);
        } catch (err) {
            alert("Follow-up failed: " + err.message);
        } finally {
            if (btn) btn.disabled = false;
        }
    }

    function resetWorkspace() {
        currentPlan = null;
        activeSession = null;
        const q = document.getElementById("dr-query-input");
        const t = document.getElementById("dr-tickers-input");
        if (q) q.value = "";
        if (t) t.value = "";
        ["dr-plan-card", "dr-progress-panel", "dr-report-panel"].forEach((id) => {
            const el = document.getElementById(id);
            if (el) el.style.display = "none";
        });
    }

    window.initDeepResearch = function () {
        if (!initialized) {
            initialized = true;
            document.getElementById("dr-generate-plan-btn")?.addEventListener("click", handleGeneratePlan);
            document.getElementById("dr-approve-run-btn")?.addEventListener("click", handleExecutePlan);
            document.getElementById("dr-new-research-btn")?.addEventListener("click", resetWorkspace);
            document.getElementById("dr-refresh-reports-btn")?.addEventListener("click", loadReportsList);
            document.getElementById("dr-followup-send-btn")?.addEventListener("click", handleSendFollowup);
            document.getElementById("dr-followup-input")?.addEventListener("keydown", (e) => {
                if (e.key === "Enter") handleSendFollowup();
            });
            document.getElementById("dr-add-step-btn")?.addEventListener("click", () => {
                if (!currentPlan) return;
                const nextNum = currentPlan.steps.length + 1;
                currentPlan.steps.push({
                    id: "step_" + nextNum,
                    question: "Additional research question",
                    sources: ["ddg_news", "ddg_web"],
                    tickers: currentPlan.tickers || [],
                    query: currentPlan.query || "",
                });
                renderPlanEditor();
            });
            document.getElementById("dr-export-md-btn")?.addEventListener("click", () => {
                if (!activeSession) return;
                window.location.href = "/api/v1/research/reports/" + encodeURIComponent(activeSession.session_id) + "/export";
            });
        }
        loadReportsList();
    };
})();
