(function () {
    const config = window.__mobileBridgeConfig || {};
    const serverMobileSid = String(config.serverMobileSid || "");
    const queryParam = String(config.queryParam || "mobile_sid");
    const headerName = String(config.headerName || "X-Mobile-Session");
    const cookieName = String(config.cookieName || "oa_mobile_sid");
    const csrfToken = String(config.csrfToken || "");
    const csrfHeaderName = String(config.csrfHeaderName || "X-CSRF-Token");
    const csrfFieldName = String(config.csrfFieldName || "_csrf");

    function getMobileSidFromCookie() {
        const encodedName = `${cookieName}=`;
        const parts = document.cookie.split(";");
        for (const rawPart of parts) {
            const part = rawPart.trim();
            if (part.startsWith(encodedName)) {
                return decodeURIComponent(part.substring(encodedName.length));
            }
        }
        return "";
    }

    function resolveMobileSid() {
        if (serverMobileSid) {
            return serverMobileSid;
        }

        const querySid = new URLSearchParams(window.location.search).get(queryParam);
        if (querySid) {
            return querySid;
        }

        return getMobileSidFromCookie();
    }

    const mobileSid = resolveMobileSid();

    function ensureHiddenField(form, fieldName, fieldValue) {
        if (!fieldValue) {
            return;
        }

        let input = form.querySelector(`input[name="${fieldName}"]`);
        if (!input) {
            input = document.createElement("input");
            input.type = "hidden";
            input.name = fieldName;
            form.appendChild(input);
        }
        input.value = fieldValue;
    }

    function buildBitrixAppUrl(targetUrl) {
        const url = new URL(targetUrl, window.location.origin);
        if (mobileSid) {
            url.searchParams.set(queryParam, mobileSid);
        }
        return url.toString();
    }

    function ensureMobileSessionField(form) {
        ensureHiddenField(form, queryParam, mobileSid);
    }

    function ensureCsrfField(form) {
        ensureHiddenField(form, csrfFieldName, csrfToken);
    }

    function isUnsafeMethod(method) {
        return ["POST", "PUT", "PATCH", "DELETE"].includes(String(method || "GET").toUpperCase());
    }

    function isInternalNavigableLink(link) {
        const href = link.getAttribute("href");
        if (!href) {
            return false;
        }
        if (
            href.startsWith("#")
            || href.startsWith("mailto:")
            || href.startsWith("tel:")
            || href.startsWith("javascript:")
        ) {
            return false;
        }
        if (link.hasAttribute("download")) {
            return false;
        }
        if (link.target && link.target !== "_self") {
            return false;
        }

        const url = new URL(href, window.location.origin);
        return url.origin === window.location.origin;
    }

    window.buildBitrixAppUrl = buildBitrixAppUrl;

    const originalFetch = window.fetch.bind(window);
    window.fetch = function (resource, options = {}) {
        const requestUrl = resource instanceof Request
            ? new URL(resource.url, window.location.origin)
            : new URL(String(resource), window.location.origin);
        const isSameOrigin = requestUrl.origin === window.location.origin;

        if (!isSameOrigin) {
            return originalFetch(resource, options);
        }

        const headers = new Headers(
            options.headers || (resource instanceof Request ? resource.headers : {})
        );
        if (mobileSid && !headers.has(headerName)) {
            headers.set(headerName, mobileSid);
        }
        const requestMethod = String(
            options.method
            || (resource instanceof Request ? resource.method : "GET")
        ).toUpperCase();
        if (csrfToken && isUnsafeMethod(requestMethod) && !headers.has(csrfHeaderName)) {
            headers.set(csrfHeaderName, csrfToken);
        }

        if (resource instanceof Request) {
            const patchedRequest = new Request(resource, { headers });
            return originalFetch(patchedRequest, options);
        }

        return originalFetch(resource, {
            ...options,
            headers,
        });
    };

    document.addEventListener("submit", (event) => {
        const form = event.target;
        if (!(form instanceof HTMLFormElement)) {
            return;
        }

        const action = form.getAttribute("action") || window.location.pathname;
        const url = new URL(action, window.location.origin);
        if (url.origin !== window.location.origin) {
            return;
        }

        ensureMobileSessionField(form);
        ensureCsrfField(form);
    }, true);

    document.addEventListener("click", (event) => {
        const target = event.target;
        if (!(target instanceof Element)) {
            return;
        }

        const navTarget = target.closest("[data-session-nav]");
        if (navTarget instanceof HTMLElement) {
            if (
                event.defaultPrevented
                || event.metaKey
                || event.ctrlKey
                || event.shiftKey
                || event.altKey
            ) {
                return;
            }

            const targetPath = navTarget.getAttribute("data-nav-path");
            if (targetPath) {
                event.preventDefault();
                window.location.assign(buildBitrixAppUrl(targetPath));
                return;
            }
        }

        const link = target.closest("a");
        if (!(link instanceof HTMLAnchorElement)) {
            return;
        }
        if (link.hasAttribute("data-session-nav")) {
            return;
        }
        if (
            event.defaultPrevented
            || event.metaKey
            || event.ctrlKey
            || event.shiftKey
            || event.altKey
        ) {
            return;
        }
        if (!isInternalNavigableLink(link)) {
            return;
        }

        event.preventDefault();
        window.location.assign(buildBitrixAppUrl(link.href));
    });
})();
