import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createContext, runInContext } from "node:vm";

const WORKER = "/static/js/bizproc-worker.js";
const SDK = "https://api.bitrix24.tech/api/v1/";
const PULL = "https://api.bitrix24.tech/api/v1/pull/";
const SESSION = "/api/bizproc/session";
const COMMANDS = "/api/bizproc/commands";
const CLOSE = (id) => `${COMMANDS}/${id}/close`;
const MEMBER = "portal-test";
const USER = 246;
const pathFor = (id, user = USER) => `/company/personal/bizproc/${id}/?USER_ID=${user}`;

const html = await readFile(new URL("../templates/bizproc_worker.html", import.meta.url), "utf8");
const source = await readFile(new URL(`..${WORKER}`, import.meta.url), "utf8");
const settle = () => new Promise((resolve) => setImmediate(resolve));

function reply(status, data) {
    return {
        status,
        ok: status >= 200 && status < 300,
        async json() {
            assert.notEqual(data, undefined, "Ответ закрытия не содержит JSON");
            return data;
        },
    };
}

function makePortal() {
    let now = 100_000;
    const tasks = new Map();
    const tokens = new Set();
    return {
        now: () => now,
        advance(ms) { now += ms; },
        addTask(id) { tasks.set(id, now + 60_000); },
        async respond({ path, method, authorization, body }, userId) {
            assert.equal(method, "POST");
            if (path === SESSION) {
                assert.equal(authorization, undefined);
                assert.deepEqual(Object.keys(body).sort(), ["access_token", "member_id"]);
                const token = `test-session-${tokens.size + 1}`;
                tokens.add(`Bearer ${token}`);
                return reply(200, { user_id: userId, session_token: token });
            }
            assert.ok(tokens.has(authorization));
            if (path === COMMANDS) {
                return reply(200, Array.from(tasks, ([task_id, deadline]) => ({
                    task_id, remaining_ms: deadline - now,
                })).filter(({ task_id, remaining_ms }) => (
                    remaining_ms > 0 && !body.shown_task_ids.includes(task_id)
                )));
            }
            const close = path.match(/^\/api\/bizproc\/commands\/(\d+)\/close$/);
            assert.ok(close, `Неожиданный запрос ${path}`);
            assert.equal(body, undefined);
            tasks.delete(Number(close[1]));
            return reply(204);
        },
    };
}

function makeTab(portal, options = {}) {
    const {
        nested = false, storage = new Map(), userId = USER, memberId = MEMBER,
        initialAuth = { member_id: memberId, access_token: "test-oauth", expires_in: portal.now() + 60_000 },
        intercept, onOpen, sdkLoad, pullLoad, pullStart, online: initialOnline = true,
    } = options;
    const scripts = [];
    const requests = [];
    const opened = [];
    const logs = [];
    const timers = [];
    const authCalls = [];
    const pullClients = [];
    const sdk = {
        init(callback) { authCalls.push("init"); callback(); },
        getAuth() { authCalls.push("get"); return initialAuth; },
        refreshAuth(callback) {
            authCalls.push("refresh");
            callback({ member_id: memberId, access_token: "test-oauth-refreshed" });
        },
        openPath(path, callback) {
            opened.push({ path, callback });
            onOpen?.(path);
        },
    };
    class PullClient {
        static SubscriptionType = { Status: "status" };
        static PullStatus = { Online: "online", Offline: "offline", Connecting: "connect" };
        subscriptions = [];
        started = false;

        constructor(config) {
            this.config = config;
            pullClients.push(this);
        }

        subscribe(subscription) {
            assert.equal(this.started, false, "Подписки должны появиться перед start()");
            this.subscriptions.push(subscription);
        }

        start() {
            assert.equal(this.subscriptions.length, 2);
            this.started = true;
            return pullStart?.();
        }
    }

    const events = new EventTarget();
    const document = new EventTarget();
    const top = { get document() { assert.fail("Доступ к DOM портала"); } };
    let online = initialOnline;
    const window = {
        top,
        parent: nested ? { get document() { assert.fail("Доступ к DOM слайдера"); } } : top,
        document,
        addEventListener: events.addEventListener.bind(events),
        navigator: { get onLine() { return online; } },
        Date: { now: portal.now },
        Error,
        setTimeout(...args) { timers.push(args); },
        setInterval(...args) { timers.push(args); },
        console: {
            info(...args) { logs.push(args); },
            warn(...args) { logs.push(args); },
            error(...args) { logs.push(args); },
        },
        sessionStorage: {
            get length() { return storage.size; },
            key(index) { return [...storage.keys()][index] ?? null; },
            getItem(key) { return storage.get(key) ?? null; },
            setItem(key, value) { storage.set(key, String(value)); },
            removeItem(key) { storage.delete(key); },
        },
        async fetch(path, { method, headers, body }) {
            const request = {
                path, method, authorization: headers.Authorization,
                body: body === undefined ? undefined : JSON.parse(body),
            };
            requests.push(request);
            return intercept?.(request) ?? portal.respond(request, userId);
        },
    };
    window.window = window;
    const context = createContext(window);
    document.createElement = (tag) => {
        assert.equal(tag, "script");
        return { remove() {} };
    };
    document.head = {
        appendChild(script) {
            scripts.push(script.src);
            if (script.src === WORKER) {
                runInContext(source, context);
                return;
            }
            const result = (script.src === SDK ? sdkLoad : pullLoad)?.();
            if (result === "hang") return;
            if (result === "fail") {
                script.onerror(new Error("test-oauth network details"));
                return;
            }
            if (script.src === SDK) {
                window.BX24 = sdk;
            } else {
                assert.equal(script.src, PULL);
                window.BX = { PullClient };
            }
            script.onload();
        },
    };
    for (const [, attributes, code] of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)) {
        assert.doesNotMatch(attributes, /\bsrc\s*=/i, "Внешний скрипт может задержать load iframe");
        runInContext(code, context);
    }

    return {
        scripts, requests, opened, storage, logs, timers, authCalls, pullClients, sdk,
        get commands() { return requests.filter(({ path }) => path === COMMANDS); },
        get paths() { return opened.map(({ path }) => path); },
        async load() { events.dispatchEvent(new Event("load")); await settle(); },
        setOnline(connected) {
            online = connected;
            events.dispatchEvent(new Event(connected ? "online" : "offline"));
        },
        focus() { events.dispatchEvent(new Event("focus")); },
        visibility(hidden) {
            document.hidden = hidden;
            document.dispatchEvent(new Event("visibilitychange"));
        },
        signal(command = "bizproc_task_open", params = {}) {
            const subscription = pullClients[0].subscriptions.find(({ moduleId }) => moduleId === "application");
            assert.equal(subscription.command, undefined);
            subscription.callback({ command, params });
        },
        status(status) {
            const subscription = pullClients[0].subscriptions.find(({ type }) => type === "status");
            subscription.callback({ status });
        },
    };
}

test("загрузка начинается после load, вложенный фрейм ничего не делает", async () => {
    const portal = makePortal();
    assert.doesNotMatch(html, /mobile-bridge|access_token|api\.bitrix24\.tech/i);
    const tab = makeTab(portal);
    assert.deepEqual(tab.scripts, []);
    await tab.load();
    assert.deepEqual(tab.scripts, [WORKER, SDK, PULL]);
    assert.deepEqual(tab.authCalls, ["init", "get"]);
    assert.equal(tab.commands.length, 1);
    assert.equal(tab.pullClients[0].config.restClient, tab.sdk);
    assert.equal(tab.pullClients[0].config.userId, USER);
    assert.ok(tab.pullClients[0].config.restApplication);
    await tab.load();
    assert.equal(tab.commands.length, 1);

    const slider = makeTab(portal, { nested: true });
    await slider.load();
    assert.deepEqual(slider.scripts.filter((script) => script !== WORKER), []);
    assert.deepEqual(slider.requests, []);
    assert.deepEqual(slider.opened, []);
});

test("после сетевого сбоя сессия и Push & Pull запускаются при восстановлении связи", async () => {
    const portal = makePortal();
    portal.addTask(58);
    let failures = 2;
    const tab = makeTab(portal, {
        online: false,
        intercept: ({ path }) => {
            if (path === SESSION && failures > 0) {
                failures -= 1;
                throw new TypeError("test-oauth network details");
            }
        },
    });
    await tab.load();
    assert.deepEqual(tab.requests.map(({ path }) => path), [SESSION]);
    assert.deepEqual(tab.timers, []);

    tab.setOnline(true);
    tab.setOnline(true);
    await settle();
    assert.deepEqual(tab.requests.map(({ path }) => path), [SESSION, SESSION]);
    assert.equal(tab.pullClients.length, 0);

    tab.setOnline(false);
    tab.setOnline(true);
    await settle();
    tab.setOnline(true);
    await settle();
    assert.deepEqual(tab.requests.map(({ path }) => path), [SESSION, SESSION, SESSION, COMMANDS]);
    assert.deepEqual(tab.scripts, [WORKER, SDK, PULL]);
    assert.deepEqual(tab.authCalls, ["init", "get"]);
    assert.equal(tab.pullClients.length, 1);
    assert.equal(tab.pullClients[0].subscriptions.length, 2);
    assert.deepEqual(tab.paths, [pathFor(58)]);
    assert.doesNotMatch(JSON.stringify(tab.logs), /test-oauth|test-session/);

    portal.addTask(59);
    tab.signal();
    await settle();
    tab.status("offline");
    portal.addTask(60);
    tab.status("online");
    await settle();
    assert.deepEqual(tab.paths, [pathFor(58), pathFor(59), pathFor(60)]);
    assert.equal(tab.commands.length, 3);
});

test("сетевой сбой fetch при online даёт один отложенный повтор POST сессии", async () => {
    const portal = makePortal();
    for (const failures of [1, 2]) {
        let attempts = 0;
        const tab = makeTab(portal, {
            intercept: ({ path }) => {
                if (path === SESSION && ++attempts <= failures) throw new TypeError("Сбой сети");
            },
        });
        await tab.load();
        assert.equal(attempts, 1);
        assert.equal(tab.timers.length, 1);
        const [retry] = tab.timers[0];
        retry();
        await settle();
        assert.equal(attempts, 2);
        assert.equal(tab.pullClients.length, failures === 1 ? 1 : 0);
        assert.equal(tab.timers.length, 1);
    }
});

for (const online of [false, true]) {
    test(`сбой загрузки SDK (${online ? "online" : "offline"}) и Push & Pull возобновляет нужный шаг`, async () => {
        const portal = makePortal();
        portal.addTask(58);
        let sdkLoads = 0;
        let pullLoads = 0;
        const tab = makeTab(portal, {
            online,
            sdkLoad: () => ++sdkLoads === 1 ? "fail" : undefined,
            pullLoad: () => ++pullLoads === 1 ? "fail" : undefined,
        });
        await tab.load();
        assert.deepEqual(tab.scripts, [WORKER, SDK]);
        assert.deepEqual(tab.requests, []);

        if (online) {
            assert.equal(tab.timers.length, 1);
            const [retry, delay] = tab.timers[0];
            assert.equal(delay, 500);
            retry();
        } else {
            assert.deepEqual(tab.timers, []);
            tab.setOnline(true);
        }
        await settle();
        assert.deepEqual(tab.scripts, [WORKER, SDK, SDK, PULL]);
        assert.deepEqual(tab.paths, [pathFor(58)]);
        assert.equal(tab.pullClients.length, 0);

        assert.equal(tab.timers.length, online ? 2 : 1);
        const [retry, delay] = tab.timers.at(-1);
        assert.equal(delay, 500);
        retry();
        await settle();
        tab.setOnline(true);
        await settle();
        assert.deepEqual(tab.scripts, [WORKER, SDK, SDK, PULL, PULL]);
        assert.deepEqual(tab.requests.map(({ path }) => path), [SESSION, COMMANDS]);
        assert.deepEqual(tab.authCalls, ["init", "get"]);
        assert.equal(tab.pullClients.length, 1);
        assert.doesNotMatch(JSON.stringify(tab.logs), /test-oauth|test-session/);
    });
}

test("сетевой сбой запуска Push & Pull повторяет запуск того же клиента", async () => {
    const portal = makePortal();
    let attempts = 0;
    const tab = makeTab(portal, {
        async pullStart() {
            if (++attempts === 1) throw new TypeError("test-oauth network details");
        },
    });
    await tab.load();
    assert.equal(attempts, 1);
    assert.equal(tab.timers.length, 1);
    tab.timers[0][0]();
    await settle();

    tab.setOnline(true);
    portal.addTask(58);
    tab.signal();
    await settle();
    assert.equal(attempts, 2);
    assert.equal(tab.pullClients.length, 1);
    assert.equal(tab.pullClients[0].subscriptions.length, 2);
    assert.deepEqual(tab.scripts, [WORKER, SDK, PULL]);
    assert.deepEqual(tab.requests.map(({ path }) => path), [SESSION, COMMANDS, COMMANDS]);
    assert.deepEqual(tab.paths, [pathFor(58)]);
    assert.doesNotMatch(JSON.stringify(tab.logs), /test-oauth|test-session/);
});

test("отказ Push & Pull в доступе не повторяет запуск при восстановлении сети", async () => {
    const portal = makePortal();
    let attempts = 0;
    const tab = makeTab(portal, {
        pullStart() {
            attempts += 1;
            return Promise.reject({ status: 403 });
        },
    });
    await tab.load();
    tab.setOnline(false);
    tab.setOnline(true);
    await settle();
    assert.equal(attempts, 1);
    assert.deepEqual(tab.timers, []);
});

test("вкладки открывают каждую команду один раз, закрытие влияет на новые показы", async () => {
    const portal = makePortal();
    const tabs = [makeTab(portal), makeTab(portal)];
    await Promise.all(tabs.map((tab) => tab.load()));
    assert.equal(tabs[0].pullClients[0].config.restApplication, tabs[1].pullClients[0].config.restApplication);
    portal.addTask(58);
    for (const tab of tabs) tab.signal("bizproc_task_open", { task_id: 99, path: "/wrong-path" });
    await settle();
    for (const tab of tabs) {
        assert.deepEqual(tab.paths, [pathFor(58)]);
        assert.equal(tab.storage.size, 1);
        assert.ok(tab.logs.some(([event, id]) => event === "[bizproc-worker] pull_signal" && id === 99));
        tab.signal("bizproc_task_open", { task_id: "58", path: "/wrong-path" });
    }
    await settle();
    for (const tab of tabs) {
        assert.deepEqual(tab.paths, [pathFor(58)]);
        assert.equal(tab.commands.length, 3);
        assert.equal(tab.logs.filter(([event]) => event === "[bizproc-worker] pull_signal").length, 1);
        assert.doesNotMatch(JSON.stringify(tab.logs), /wrong-path/);
        const reload = makeTab(portal, { storage: tab.storage });
        await reload.load();
        assert.deepEqual(reload.commands[0].body.shown_task_ids, [58]);
        assert.deepEqual(reload.paths, []);
        assert.deepEqual(reload.requests.map(({ path }) => path), [SESSION, COMMANDS]);
    }

    portal.advance(20_000);
    const third = makeTab(portal);
    await third.load();
    assert.deepEqual(third.paths, [pathFor(58)]);
    third.opened[0].callback({ result: "close" });
    await settle();
    const fourth = makeTab(portal);
    await fourth.load();
    assert.deepEqual(third.requests.map(({ path }) => path), [SESSION, COMMANDS, CLOSE(58)]);
    assert.deepEqual(fourth.paths, []);
    for (const tab of tabs) {
        assert.deepEqual(tab.requests.filter(({ path }) => path === CLOSE(58)), []);
        assert.deepEqual(tab.paths, [pathFor(58)]);
    }
});

test("метки разделены по порталу и подтверждённому сотруднику", async () => {
    const portal = makePortal();
    portal.addTask(58);
    const storage = new Map();
    const combinations = [
        { memberId: MEMBER, userId: USER },
        { memberId: MEMBER, userId: 247 },
        { memberId: "another-portal", userId: USER },
    ];
    for (const combination of combinations) {
        const tab = makeTab(portal, { ...combination, storage });
        await tab.load();
        assert.deepEqual(tab.paths, [pathFor(58, combination.userId)]);
    }
    assert.equal(storage.size, combinations.length);
    assert.doesNotMatch(JSON.stringify([...storage]), /test-oauth|test-session/);
});

test("две формы открываются сразу, error снимает метку, close отправляет только свой ID", async () => {
    const portal = makePortal();
    portal.addTask(58);
    portal.addTask(59);
    const storage = new Map();
    const marksAtOpen = [];
    const tab = makeTab(portal, {
        storage,
        onOpen() { marksAtOpen.push(storage.size); },
    });
    await tab.load();
    assert.deepEqual(tab.paths, [pathFor(58), pathFor(59)]);
    tab.opened[0].callback({ result: "error", details: "test-oauth" });
    tab.opened[1].callback({ result: "close" });
    await settle();
    assert.equal(storage.size, 1);
    assert.equal(tab.commands.length, 1);
    assert.deepEqual(tab.requests.map(({ path }) => path), [SESSION, COMMANDS, CLOSE(59)]);
    assert.doesNotMatch(JSON.stringify(tab.logs), /test-oauth|test-session/);
    tab.signal();
    await settle();
    assert.deepEqual(tab.paths, [pathFor(58), pathFor(59), pathFor(58)]);
    assert.deepEqual(marksAtOpen, [1, 2, 2]);
});

test("первый запрос независим от загрузки и запуска Push & Pull", async () => {
    const portal = makePortal();
    portal.addTask(58);
    for (const options of [
        { pullLoad: () => "hang" },
        { pullLoad: () => "fail" },
        { pullStart: () => new Promise(() => {}) },
        { pullStart: () => ({ then: (_, reject) => reject(new Error("test-oauth details")) }) },
    ]) {
        const tab = makeTab(portal, options);
        await tab.load();
        assert.equal(tab.commands.length, 1);
        assert.deepEqual(tab.paths, [pathFor(58)]);
        assert.doesNotMatch(JSON.stringify(tab.logs), /test-oauth|test-session/);
    }
});

test("фокус, видимость и ход часов не запускают запросы, сигнал и восстановление запускают по одному", async () => {
    const portal = makePortal();
    portal.addTask(58);
    const tab = makeTab(portal);
    await tab.load();
    tab.status("connect");
    tab.status("online");
    tab.status("online");
    const other = makeTab(portal);
    await other.load();
    portal.advance(120_000);
    tab.visibility(true);
    other.focus();
    tab.visibility(false);
    tab.focus();
    tab.signal("irrelevant", { task_id: 58 });
    await settle();
    assert.equal(tab.commands.length, 1);
    assert.equal(other.commands.length, 1);
    assert.deepEqual(tab.timers, []);
    assert.deepEqual(other.timers, []);

    tab.signal();
    await settle();
    assert.equal(tab.commands.length, 2);
    assert.deepEqual(tab.commands[1].body.shown_task_ids, []);
    assert.equal(tab.storage.size, 0);
    tab.status("offline");
    tab.status("connect");
    tab.status("online");
    tab.status("online");
    await settle();
    assert.equal(tab.commands.length, 3);
    assert.deepEqual(tab.paths, [pathFor(58)]);
});

test("сигналы во время запроса ставят следующий запрос в очередь один раз", async () => {
    const portal = makePortal();
    let complete;
    const replyOnce = new Promise((resolve) => { complete = resolve; });
    const tab = makeTab(portal, {
        intercept: ({ path }) => path === COMMANDS && complete ? replyOnce : undefined,
    });
    await tab.load();
    tab.signal();
    tab.signal();
    tab.signal();
    await settle();
    assert.equal(tab.commands.length, 1);
    assert.deepEqual(tab.paths, []);
    portal.addTask(58);
    complete(reply(200, []));
    complete = undefined;
    await settle();
    assert.equal(tab.commands.length, 2);
    assert.deepEqual(tab.paths, [pathFor(58)]);
});

for (const elapsed of [30_000, 60_000]) {
    test(`восстановление достаёт команды и повторяет закрытие при остатке срока (${elapsed} мс)`, async () => {
        const portal = makePortal();
        portal.addTask(58);
        let networkDown = false;
        const tab = makeTab(portal, {
            intercept: ({ path }) => {
                if (networkDown && path === CLOSE(58)) throw new Error("test-session network details");
            },
        });
        await tab.load();
        tab.status("online");
        networkDown = true;
        tab.status("offline");
        tab.opened[0].callback({ result: "close" });
        portal.addTask(59);
        await settle();
        assert.deepEqual(tab.paths, [pathFor(58)]);
        assert.deepEqual(tab.requests.map(({ path }) => path), [SESSION, COMMANDS, CLOSE(58)]);

        portal.advance(elapsed);
        networkDown = false;
        tab.status("connect");
        tab.status("online");
        await settle();
        const stillValid = elapsed < 60_000;
        assert.deepEqual(tab.requests.slice(3).map(({ path }) => path), stillValid ? [CLOSE(58), COMMANDS] : [COMMANDS]);
        assert.deepEqual(tab.paths, stillValid ? [pathFor(58), pathFor(59)] : [pathFor(58)]);
        assert.doesNotMatch(JSON.stringify(tab.logs), /test-oauth|test-session/);
    });
}

test("учитываются задержка сети, ожидание предыдущего вызова SDK и срок отметки", async () => {
    const portal = makePortal();
    let firstRequest = true;
    const tab = makeTab(portal, {
        intercept: ({ path }) => {
            if (path !== COMMANDS || !firstRequest) return;
            firstRequest = false;
            portal.advance(10_000);
            return reply(200, [
                { task_id: 57, remaining_ms: 10_000 },
                { task_id: 58, remaining_ms: 50_000 },
                { task_id: 59, remaining_ms: 11_000 },
            ]);
        },
        onOpen(path) { if (path === pathFor(58)) portal.advance(1000); },
    });
    portal.addTask(58);
    await tab.load();
    assert.deepEqual(tab.paths, [pathFor(58)]);
    portal.advance(44_000);
    const reload = makeTab(portal, { storage: tab.storage });
    await reload.load();
    assert.deepEqual(reload.commands[0].body.shown_task_ids, [58]);
    assert.deepEqual(reload.paths, []);
});

test("истёкший или отсутствующий OAuth обновляется до выдачи сессии", async () => {
    const portal = makePortal();
    for (const initialAuth of [false, {
        member_id: MEMBER, access_token: "test-oauth-expired", expires_in: portal.now(),
    }]) {
        const tab = makeTab(portal, { initialAuth });
        await tab.load();
        assert.deepEqual(tab.authCalls, ["init", "get", "refresh"]);
        assert.deepEqual(tab.requests[0].body, { member_id: MEMBER, access_token: "test-oauth-refreshed" });
        assert.equal(tab.commands.length, 1);
    }
});

for (const succeeds of [true, false]) {
    test(`первый 401 сессии запускает одно обновление OAuth (повтор ${succeeds ? "успешен" : "отклонён"})`, async () => {
        const portal = makePortal();
        const tab = makeTab(portal, {
            intercept: ({ path, body }) => {
                if (path === SESSION && (body.access_token === "test-oauth" || !succeeds)) return reply(401);
            },
        });
        await tab.load();
        tab.setOnline(false);
        tab.setOnline(true);
        await settle();
        assert.deepEqual(tab.authCalls, ["init", "get", "refresh"]);
        assert.deepEqual(tab.requests.filter(({ path }) => path === SESSION).map(({ body }) => body.access_token), [
            "test-oauth", "test-oauth-refreshed",
        ]);
        assert.equal(tab.commands.length, succeeds ? 1 : 0);
        assert.deepEqual(tab.timers, []);
    });
}

test("сетевой сбой после обновления OAuth повторяет POST с обновлённым токеном", async () => {
    const portal = makePortal();
    let failed = false;
    const tab = makeTab(portal, {
        intercept: ({ path, body }) => {
            if (path !== SESSION) return;
            if (body.access_token === "test-oauth") return reply(401);
            if (!failed) {
                failed = true;
                throw new TypeError("test-oauth network details");
            }
        },
    });
    await tab.load();
    assert.equal(tab.timers.length, 1);
    tab.timers[0][0]();
    await settle();
    assert.deepEqual(tab.authCalls, ["init", "get", "refresh"]);
    assert.deepEqual(tab.requests.filter(({ path }) => path === SESSION).map(({ body }) => body.access_token), [
        "test-oauth", "test-oauth-refreshed", "test-oauth-refreshed",
    ]);
    assert.equal(tab.commands.length, 1);
    assert.equal(tab.pullClients.length, 1);
});

test("401 сессии после обновления OAuth не запускает повторное обновление", async () => {
    const portal = makePortal();
    const intercept = ({ path, body }) => {
        if (path === COMMANDS || (path === SESSION && body.access_token === "test-oauth-refreshed")) {
            return reply(401);
        }
    };
    const startup = makeTab(portal, { initialAuth: false, intercept });
    const commands = makeTab(portal, { intercept });
    await Promise.all([startup.load(), commands.load()]);
    for (const tab of [startup, commands]) assert.deepEqual(tab.authCalls, ["init", "get", "refresh"]);
    assert.deepEqual(startup.requests.map(({ path }) => path), [SESSION]);
    assert.deepEqual(commands.requests.map(({ path }) => path), [SESSION, COMMANDS, SESSION]);
});

test("401 обновляет сессию и повторяет чтение или закрытие один раз", async () => {
    const portal = makePortal();
    portal.addTask(58);
    const retried = new Set();
    const tab = makeTab(portal, {
        intercept: ({ path }) => {
            if ((path === COMMANDS || path === CLOSE(58)) && !retried.has(path)) {
                retried.add(path);
                return reply(401);
            }
        },
    });
    await tab.load();
    assert.deepEqual(tab.paths, [pathFor(58)]);
    tab.opened[0].callback({ result: "close" });
    await settle();
    assert.deepEqual(tab.authCalls, ["init", "get", "refresh", "refresh"]);
    assert.deepEqual(tab.requests.map(({ path }) => path), [
        SESSION, COMMANDS, SESSION, COMMANDS, CLOSE(58), SESSION, CLOSE(58),
    ]);
    assert.deepEqual(tab.commands[0].body, tab.commands[1].body);
    assert.deepEqual(tab.requests.filter(({ authorization }) => authorization).map(({ authorization }) => authorization), [
        "Bearer test-session-1", "Bearer test-session-2", "Bearer test-session-2", "Bearer test-session-3",
    ]);
    assert.doesNotMatch(JSON.stringify({ logs: tab.logs, storage: [...tab.storage] }), /test-oauth|test-session/);
});

test("второй 401 завершает попытку без открытия или цикла обновления", async () => {
    const portal = makePortal();
    const tab = makeTab(portal, { intercept: ({ path }) => path === COMMANDS ? reply(401) : undefined });
    await tab.load();
    assert.deepEqual(tab.authCalls, ["init", "get", "refresh"]);
    assert.equal(tab.commands.length, 2);
    assert.deepEqual(tab.paths, []);
    assert.doesNotMatch(JSON.stringify(tab.logs), /test-oauth|test-session/);
});
