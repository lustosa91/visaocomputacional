/* Editor visual de zonas de interesse normalizadas (0..1) sobre canvas com suporte a mouse e toque (§4.9) */

(function () {
    "use strict";

    window.ZonesEditor = function (canvasId, hiddenInputId, snapshotUrlOrData) {
        const canvas = document.getElementById(canvasId);
        const hiddenInput = document.getElementById(hiddenInputId);
        if (!canvas || !hiddenInput) return null;

        const ctx = canvas.getContext("2d");
        let zones = [];
        let currentPoly = [];
        let dragging = null; // {zIdx, pIdx}
        let longPressTimer = null;
        const bgImg = new Image();
        let bgLoaded = false;

        try {
            const parsed = JSON.parse(hiddenInput.value || "{}");
            if (Array.isArray(parsed.zonas)) {
                zones = parsed.zonas;
            }
        } catch (_) {}

        function syncInput() {
            hiddenInput.value = JSON.stringify({ zonas: zones });
        }

        function draw() {
            ctx.clearRect(0, 0, canvas.width, canvas.height);
            if (bgLoaded) {
                ctx.drawImage(bgImg, 0, 0, canvas.width, canvas.height);
            } else {
                ctx.fillStyle = "#222";
                ctx.fillRect(0, 0, canvas.width, canvas.height);
                ctx.fillStyle = "#aaa";
                ctx.font = "14px sans-serif";
                ctx.fillText("Sem snapshot — execute o teste de conexão para carregar a imagem", 16, 30);
            }

            // Zonas fechadas
            zones.forEach((poly) => {
                if (poly.length < 3) return;
                ctx.beginPath();
                poly.forEach(([nx, ny], idx) => {
                    const x = nx * canvas.width;
                    const y = ny * canvas.height;
                    if (idx === 0) ctx.moveTo(x, y);
                    else ctx.lineTo(x, y);
                });
                ctx.closePath();
                ctx.fillStyle = "rgba(13, 110, 253, 0.25)";
                ctx.fill();
                ctx.lineWidth = 2;
                ctx.strokeStyle = "#0d6efd";
                ctx.stroke();

                poly.forEach(([nx, ny]) => {
                    ctx.beginPath();
                    ctx.arc(nx * canvas.width, ny * canvas.height, 6, 0, Math.PI * 2);
                    ctx.fillStyle = "#fff";
                    ctx.fill();
                    ctx.strokeStyle = "#0d6efd";
                    ctx.stroke();
                });
            });

            // Polígono em construção
            if (currentPoly.length > 0) {
                ctx.beginPath();
                currentPoly.forEach(([nx, ny], idx) => {
                    const x = nx * canvas.width;
                    const y = ny * canvas.height;
                    if (idx === 0) ctx.moveTo(x, y);
                    else ctx.lineTo(x, y);
                });
                ctx.strokeStyle = "#ffc107";
                ctx.lineWidth = 2;
                ctx.stroke();

                currentPoly.forEach(([nx, ny], idx) => {
                    ctx.beginPath();
                    ctx.arc(nx * canvas.width, ny * canvas.height, idx === 0 ? 8 : 6, 0, Math.PI * 2);
                    ctx.fillStyle = idx === 0 ? "#198754" : "#ffc107";
                    ctx.fill();
                });
            }
        }

        function getNormCoords(clientX, clientY) {
            const rect = canvas.getBoundingClientRect();
            const x = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
            const y = Math.max(0, Math.min(1, (clientY - rect.top) / rect.height));
            return [Number(x.toFixed(4)), Number(y.toFixed(4))];
        }

        function findVertex(nx, ny) {
            const tol = 14 / Math.max(canvas.width, 1);
            for (let z = 0; z < zones.length; z++) {
                for (let p = 0; p < zones[z].length; p++) {
                    const [vx, vy] = zones[z][p];
                    if (Math.hypot(vx - nx, vy - ny) <= tol) return { zIdx: z, pIdx: p };
                }
            }
            return null;
        }

        canvas.addEventListener("pointerdown", (e) => {
            if (e.button === 2) return;
            const [nx, ny] = getNormCoords(e.clientX, e.clientY);

            // Long press touch para remover vértice
            longPressTimer = setTimeout(() => {
                const hit = findVertex(nx, ny);
                if (hit) {
                    zones[hit.zIdx].splice(hit.pIdx, 1);
                    if (zones[hit.zIdx].length < 3) zones.splice(hit.zIdx, 1);
                    syncInput();
                    draw();
                    dragging = null;
                }
            }, 600);

            const hit = findVertex(nx, ny);
            if (hit) {
                dragging = hit;
                return;
            }

            if (currentPoly.length >= 3) {
                const [fx, fy] = currentPoly[0];
                if (Math.hypot(fx - nx, fy - ny) <= (16 / Math.max(canvas.width, 1))) {
                    zones.push(currentPoly);
                    currentPoly = [];
                    syncInput();
                    draw();
                    return;
                }
            }
            currentPoly.push([nx, ny]);
            draw();
        });

        canvas.addEventListener("pointermove", (e) => {
            if (longPressTimer) {
                clearTimeout(longPressTimer);
                longPressTimer = null;
            }
            if (!dragging) return;
            const [nx, ny] = getNormCoords(e.clientX, e.clientY);
            zones[dragging.zIdx][dragging.pIdx] = [nx, ny];
            syncInput();
            draw();
        });

        canvas.addEventListener("pointerup", () => {
            if (longPressTimer) {
                clearTimeout(longPressTimer);
                longPressTimer = null;
            }
            dragging = null;
        });

        canvas.addEventListener("contextmenu", (e) => {
            e.preventDefault();
            const [nx, ny] = getNormCoords(e.clientX, e.clientY);
            const hit = findVertex(nx, ny);
            if (hit) {
                zones[hit.zIdx].splice(hit.pIdx, 1);
                if (zones[hit.zIdx].length < 3) zones.splice(hit.zIdx, 1);
                syncInput();
                draw();
            }
        });

        if (snapshotUrlOrData) {
            bgImg.onload = () => {
                bgLoaded = true;
                draw();
            };
            bgImg.src = snapshotUrlOrData;
        }
        draw();

        return {
            newZone: () => {
                if (currentPoly.length >= 3) {
                    zones.push(currentPoly);
                    syncInput();
                }
                currentPoly = [];
                draw();
            },
            clearAll: () => {
                zones = [];
                currentPoly = [];
                syncInput();
                draw();
            },
            setImage: (src) => {
                bgImg.onload = () => {
                    bgLoaded = true;
                    draw();
                };
                bgImg.src = src;
            },
        };
    };
})();
