(function () {
    "use strict";

    if (window.parent !== window.top) return;

    const api = "/api/bizproc";
    const pendingClosures = new Map();
    let sdk;
    let session;
    let storagePrefix;
    let refreshing;
    let checking = false;
    let nextReason;

    async function retryOnOnline(operation, failure) {
        let firstAttempt = true;
        while (true) {
            const pending = operation();
            try {
                return await pending;
            } catch (error) {
                // Push & Pull возвращает ошибки доступа объектами, сетевой отказ приходит как Error.
                if (!(error instanceof Error)) throw error;
                console.warn(`[bizproc-worker] ${failure}`);
            }
            if (firstAttempt && navigator.onLine) {
                await new Promise((resolve) => setTimeout(resolve, 500));
            } else {
                await new Promise((resolve) => window.addEventListener("online", resolve, { once: true }));
            }
            firstAttempt = false;
        }
    }

    function loadScript(src) {
        return new Promise((resolve, reject) => {
            const script = document.createElement("script");
            script.src = src;
            script.onload = resolve;
            script.onerror = () => {
                script.remove();
                reject(new Error("Script load failed"));
            };
            document.head.appendChild(script);
        });
    }

    function post(path, body, token) {
        const headers = {};
        if (body !== undefined) headers["Content-Type"] = "application/json";
        if (token) headers.Authorization = `Bearer ${token}`;
        return fetch(`${api}${path}`, {
            method: "POST",
            credentials: "omit",
            headers,
            body: JSON.stringify(body),
        });
    }

    function isId(value) {
        return Number.isInteger(value) && value > 0 && value <= 2147483647;
    }

    function refreshAuth() {
        return new Promise((resolve) => sdk.refreshAuth(resolve));
    }

    async function createSession(auth, { allowRefresh = false, duringStartup = false } = {}) {
        if (!auth?.member_id || !auth.access_token) throw new Error("Missing SDK authorization");
        const request = () => post("/session", {
            member_id: auth.member_id,
            access_token: auth.access_token,
        });
        const response = await (duringStartup ? retryOnOnline(request, "startup_failed") : request());
        if (response.status === 401 && allowRefresh) {
            return createSession(await refreshAuth(), { duringStartup });
        }
        if (!response.ok) throw new Error("Worker session rejected");
        const { user_id: userId, session_token: token } = await response.json();
        if (!isId(userId) || typeof token !== "string" || !token) {
            throw new Error("Invalid worker session");
        }
        return { memberId: auth.member_id, userId, token };
    }

    async function refreshSession() {
        const renewed = await createSession(await refreshAuth());
        if (renewed.userId !== session.userId || renewed.memberId !== session.memberId) {
            throw new Error("Worker identity changed");
        }
        session = renewed;
    }

    async function authorizedPost(path, body, retryUntil = Infinity) {
        const original = session;
        const response = await post(path, body, original.token);
        if (response.status !== 401 || Date.now() >= retryUntil) return response;

        if (original === session) {
            refreshing ??= refreshSession().finally(() => { refreshing = undefined; });
            await refreshing;
        }
        if (Date.now() >= retryUntil) return response;
        return post(path, body, session.token);
    }

    function shownTaskIds() {
        const ids = [];
        const now = Date.now();
        for (let index = sessionStorage.length - 1; index >= 0; index--) {
            const key = sessionStorage.key(index);
            if (!key?.startsWith(storagePrefix)) continue;

            const id = Number(key.slice(storagePrefix.length));
            if (isId(id) && Number(sessionStorage.getItem(key)) > now) ids.push(id);
            else sessionStorage.removeItem(key);
        }
        return ids;
    }

    async function sendClose(taskId, retryUntil) {
        try {
            const response = await authorizedPost(`/commands/${taskId}/close`, undefined, retryUntil);
            if (response.status !== 204) throw new Error("Close rejected");
            pendingClosures.delete(taskId);
            console.info("[bizproc-worker] close_sent", taskId);
        } catch {
            console.warn("[bizproc-worker] close_failed", taskId);
        }
    }

    async function retryClosures() {
        for (const [taskId, deadline] of pendingClosures) {
            if (Date.now() < deadline) await sendClose(taskId, deadline);
            else pendingClosures.delete(taskId);
        }
    }

    function openTask({ task_id: taskId, remaining_ms: remainingMs }, requestedAt, receivedAt) {
        if (!isId(taskId) || !Number.isInteger(remainingMs)) return;
        const retryUntil = requestedAt + remainingMs;
        const key = `${storagePrefix}${taskId}`;
        const now = Date.now();
        if (retryUntil <= now || Number(sessionStorage.getItem(key)) > now) return;

        // Верхняя оценка срока удерживает метку, пока сервер ещё может выдать команду.
        sessionStorage.setItem(key, String(receivedAt + remainingMs));
        const onResult = (response) => {
            if (response?.result === "error") {
                sessionStorage.removeItem(key);
                console.warn("[bizproc-worker] open_error", taskId);
            } else if (response?.result === "close") {
                console.info("[bizproc-worker] slider_closed", taskId);
                if (Date.now() < retryUntil) pendingClosures.set(taskId, retryUntil);
                void sendClose(taskId);
            }
        };
        const path = `/company/personal/bizproc/${taskId}/?USER_ID=${session.userId}`;
        console.info("[bizproc-worker] open_requested", taskId);
        try {
            sdk.openPath(path, onResult);
        } catch {
            onResult({ result: "error" });
        }
    }

    async function fetchCommands(reason) {
        console.info("[bizproc-worker] commands", reason);
        try {
            if (reason === "reconnect") await retryClosures();
            const body = { shown_task_ids: shownTaskIds() };
            const requestedAt = Date.now();
            const response = await authorizedPost("/commands", body);
            const receivedAt = Date.now();
            if (!response.ok) throw new Error("Commands rejected");
            const commands = await response.json();
            for (const command of commands) openTask(command, requestedAt, receivedAt);
        } catch {
            console.warn("[bizproc-worker] commands_failed", reason);
        }
    }

    async function requestCommands(reason) {
        if (nextReason !== "reconnect") nextReason = reason;
        if (checking) return;

        checking = true;
        while (nextReason) {
            const pendingReason = nextReason;
            nextReason = undefined;
            await fetchCommands(pendingReason);
        }
        checking = false;
    }

    async function startPull() {
        try {
            await retryOnOnline(() => loadScript("https://api.bitrix24.tech/api/v1/pull/"), "pull_failed");
            const { PullClient } = window.BX;
            const client = new PullClient({
                restApplication: `autobro-bizproc-${session.memberId}`,
                restClient: sdk,
                userId: session.userId,
            });
            let disconnected = false;
            client.subscribe({
                moduleId: "application",
                callback(data) {
                    if (data?.command !== "bizproc_task_open") return;
                    const taskId = data.params?.task_id;
                    if (isId(taskId)) console.info("[bizproc-worker] pull_signal", taskId);
                    void requestCommands("pull");
                },
            });
            client.subscribe({
                type: PullClient.SubscriptionType.Status,
                callback({ status }) {
                    if (status === PullClient.PullStatus.Offline) disconnected = true;
                    if (disconnected && status === PullClient.PullStatus.Online) {
                        disconnected = false;
                        void requestCommands("reconnect");
                    }
                },
            });
            await retryOnOnline(() => client.start(), "pull_failed");
        } catch {
            console.warn("[bizproc-worker] pull_failed");
        }
    }

    async function start() {
        await retryOnOnline(() => loadScript("https://api.bitrix24.tech/api/v1/"), "startup_failed");
        sdk = window.BX24;
        await new Promise((resolve) => sdk.init(resolve));
        const auth = sdk.getAuth();
        const hasFreshAuth = auth?.expires_in > Date.now();
        session = await createSession(hasFreshAuth ? auth : await refreshAuth(), {
            allowRefresh: hasFreshAuth,
            duringStartup: true,
        });
        storagePrefix = `bizproc:${encodeURIComponent(session.memberId)}:${session.userId}:`;
        void requestCommands("startup");
        void startPull();
    }

    start().catch(() => console.warn("[bizproc-worker] startup_failed"));
})();
