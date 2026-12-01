document.addEventListener("DOMContentLoaded", function() {
    const sidebar = document.querySelector(".sl-sidebar");
    const toggleBtn = document.querySelector("[data-sidebar-toggle]");
    const closeBtns = document.querySelectorAll("[data-sidebar-close]");
    const menuGroups = document.querySelectorAll(".sl-menu-group");

    const themeToggle = document.querySelector("[data-theme-toggle]");
    const themeText = document.querySelector(".sl-theme-text");

    const COLLAPSED_KEY = "schoolLinkSidebarCollapsed";
    const THEME_KEY = "schoolLinkTheme";

    function isMobile() {
        return window.innerWidth < 992;
    }

    function openSidebar() {
        if (!sidebar) return;

        sidebar.classList.add("show");
        document.body.classList.add("sidebar-open");
    }

    function closeSidebar() {
        if (!sidebar) return;

        sidebar.classList.remove("show");
        document.body.classList.remove("sidebar-open");
    }

    function applySavedDesktopState() {
        if (isMobile()) {
            document.body.classList.remove("sidebar-collapsed");
            return;
        }

        const saved = localStorage.getItem(COLLAPSED_KEY);

        if (saved === "yes") {
            document.body.classList.add("sidebar-collapsed");
        } else {
            document.body.classList.remove("sidebar-collapsed");
        }
    }

    function applyTheme(theme) {
        const isSwahili = document.documentElement.lang.toLowerCase().startsWith("sw");
        if (theme === "dark") {
            document.documentElement.setAttribute("data-theme", "dark");
            if (themeText) {
                themeText.textContent = isSwahili ? "Mwonekano mweupe" : "Light mode";
            }
        } else {
            document.documentElement.setAttribute("data-theme", "light");
            if (themeText) {
                themeText.textContent = isSwahili ? "Mwonekano mweusi" : "Dark mode";
            }
        }
        if (themeToggle) themeToggle.setAttribute("aria-checked", theme === "dark" ? "true" : "false");
        document.dispatchEvent(new CustomEvent("schoollink:themechange", { detail: { theme: theme } }));
    }

    function loadTheme() {
        const savedTheme = localStorage.getItem(THEME_KEY);

        if (savedTheme === "dark") {
            applyTheme("dark");
        } else {
            applyTheme("light");
        }
    }

    function toggleTheme() {
        const currentTheme = document.documentElement.getAttribute("data-theme");

        if (currentTheme === "dark") {
            localStorage.setItem(THEME_KEY, "light");
            applyTheme("light");
        } else {
            localStorage.setItem(THEME_KEY, "dark");
            applyTheme("dark");
        }
    }

    function keepActiveMenuVisible() {
        const activeLink = document.querySelector(
            ".sl-sidebar .sl-submenu-link.active, .sl-sidebar .sl-menu-link.active"
        );

        if (!activeLink || !sidebar || isMobile()) return;

        setTimeout(function() {
            const top = activeLink.offsetTop - 120;

            sidebar.scrollTo({
                top: top > 0 ? top : 0,
                behavior: "smooth"
            });
        }, 150);
    }

    function closeOtherMenus(currentGroup) {
        menuGroups.forEach(function(otherGroup) {
            if (otherGroup !== currentGroup) {
                otherGroup.classList.remove("open");
                syncMenuState(otherGroup);
            }
        });
    }

    function syncMenuState(group) {
        const button = group.querySelector(":scope > .sl-menu-toggle");
        if (button) button.setAttribute("aria-expanded", group.classList.contains("open") ? "true" : "false");
    }

    loadTheme();
    applySavedDesktopState();
    keepActiveMenuVisible();

    if (themeToggle) {
        themeToggle.addEventListener("click", function(event) {
            event.preventDefault();
            toggleTheme();
        });
    }

    if (toggleBtn) {
        toggleBtn.addEventListener("click", function() {
            if (isMobile()) {
                if (sidebar && sidebar.classList.contains("show")) {
                    closeSidebar();
                } else {
                    openSidebar();
                }

                return;
            }

            document.body.classList.toggle("sidebar-collapsed");

            if (document.body.classList.contains("sidebar-collapsed")) {
                localStorage.setItem(COLLAPSED_KEY, "yes");
            } else {
                localStorage.setItem(COLLAPSED_KEY, "no");
            }
        });
    }

    closeBtns.forEach(function(btn) {
        btn.addEventListener("click", closeSidebar);
    });

    menuGroups.forEach(function(group) {
        const toggle = group.querySelector(".sl-menu-toggle");

        if (!toggle) return;

        syncMenuState(group);

        toggle.addEventListener("click", function() {
            if (!isMobile() && document.body.classList.contains("sidebar-collapsed")) {
                document.body.classList.remove("sidebar-collapsed");
                localStorage.setItem(COLLAPSED_KEY, "no");
            }

            const isOpen = group.classList.contains("open");

            closeOtherMenus(group);

            if (isOpen) {
                group.classList.remove("open");
            } else {
                group.classList.add("open");

                setTimeout(function() {
                    if (!sidebar) return;

                    const groupTop = group.offsetTop - 90;

                    sidebar.scrollTo({
                        top: groupTop > 0 ? groupTop : 0,
                        behavior: "smooth"
                    });
                }, 80);
            }
            syncMenuState(group);
        });
    });

    // Native selects cannot expose their popup state through CSS alone.
    // Keep the visible chevron in sync with pointer/keyboard selection.
    document.querySelectorAll("select:not([multiple]):not([size])").forEach(function(select) {
        select.classList.add("sl-native-select");
        select.addEventListener("pointerdown", function() {
            this.classList.toggle("sl-select-open");
        });
        select.addEventListener("change", function() {
            this.classList.remove("sl-select-open");
        });
        select.addEventListener("blur", function() {
            this.classList.remove("sl-select-open");
        });
        select.addEventListener("keydown", function(event) {
            if (event.key === "Escape" || event.key === "Enter" || event.key === "Tab") {
                this.classList.remove("sl-select-open");
            } else if (event.key === " " || event.key === "ArrowDown" || event.key === "ArrowUp") {
                this.classList.add("sl-select-open");
            }
        });
    });

    // Every search field can be cleared with the built-in browser X.
    // Old search terms clear immediately on focus for a fresh query.
    document.querySelectorAll('input[type="search"], input[name="q"], input[name="query"], input[placeholder*="Search"], input[placeholder*="Tafuta"]').forEach(function(input) {
        if (input.type === "text") input.type = "search";
        if (input.type !== "search") return;
        input.setAttribute("enterkeyhint", "search");
        input.addEventListener("focus", function () {
            if (this.value) this.value = "";
        });
    });

    document.querySelectorAll(".sl-sidebar a").forEach(function(link) {
        link.addEventListener("click", function() {
            if (isMobile()) {
                closeSidebar();
            }
        });
    });

    // Subscription cards: switch the displayed quote without changing any
    // server-side amounts or starting a checkout flow.
    document.querySelectorAll("[data-slp-pricing]").forEach(function(pricing) {
        const buttons = pricing.querySelectorAll("[data-slp-switch]");

        buttons.forEach(function(button) {
            button.addEventListener("click", function() {
                const cycle = button.getAttribute("data-slp-switch");
                if (cycle !== "monthly" && cycle !== "annual") return;

                pricing.setAttribute("data-slp-cycle", cycle);
                buttons.forEach(function(item) {
                    const active = item.getAttribute("data-slp-switch") === cycle;
                    item.classList.toggle("is-active", active);
                    item.setAttribute("aria-pressed", String(active));
                });
            });
        });
    });

    // Keep the school-only subscription badge current even if a dashboard is
    // left open overnight. The school billing timezone is Africa/Dar_es_Salaam.
    document.querySelectorAll("[data-sl-subscription-countdown]").forEach(function(badge) {
        const expiry = badge.getAttribute("data-expiry");
        if (!/^\d{4}-\d{2}-\d{2}$/.test(expiry || "")) return;
        const [year, month, day] = expiry.split("-").map(Number);
        const expiryDay = Date.UTC(year, month - 1, day);
        const grace = Math.max(0, Number(badge.getAttribute("data-grace-days")) || 0);
        const status = badge.getAttribute("data-subscription-status");
        const sw = (badge.getAttribute("data-language") || "en").toLowerCase().startsWith("sw");
        const text = badge.querySelector(".sl-plan-clock");
        const compact = badge.querySelector(".sl-plan-clock-compact");
        if (!text) return;

        function refresh() {
            const parts = new Intl.DateTimeFormat("en-GB", {
                timeZone: "Africa/Dar_es_Salaam", year: "numeric", month: "2-digit", day: "2-digit"
            }).formatToParts(new Date());
            const get = key => Number(parts.find(item => item.type === key).value);
            const todayDay = Date.UTC(get("year"), get("month") - 1, get("day"));
            const days = Math.round((expiryDay - todayDay) / 86400000);
            let urgency = "normal";
            let label;

            if (status === "expired" || days < -grace) {
                urgency = "expired";
                label = days < 0
                    ? (sw ? `Umeisha siku ${-days} ${days === -1 ? "iliyopita" : "zilizopita"}` : `Expired ${-days} day${days === -1 ? "" : "s"} ago`)
                    : (sw ? "Ufikiaji umezuiwa" : "Access restricted");
            } else if (days < 0) {
                urgency = "grace";
                label = sw ? `Uliisha siku ${-days} ${days === -1 ? "iliyopita" : "zilizopita"}` : `Ended ${-days} day${days === -1 ? "" : "s"} ago`;
            } else if (days === 0) {
                urgency = "today";
                label = sw ? "Unaisha leo" : "Expires today";
            } else {
                urgency = days <= 7 ? "warning" : "normal";
                label = sw ? `Siku ${days} ${days === 1 ? "imebaki" : "zimebaki"}` : `${days} day${days === 1 ? "" : "s"} left`;
            }

            badge.classList.remove("sl-plan-indicator-normal", "sl-plan-indicator-warning", "sl-plan-indicator-today", "sl-plan-indicator-grace", "sl-plan-indicator-expired");
            badge.classList.add(`sl-plan-indicator-${urgency}`);
            text.textContent = ["warning", "today", "grace", "expired"].includes(urgency) ? `⚠ ${label}` : label;
            if (compact) {
                compact.textContent = urgency === "expired" || urgency === "grace"
                    ? (days < 0 ? `⚠ +${-days}d` : "⚠ Expired")
                    : urgency === "today" ? "⚠ 0d"
                    : urgency === "warning" ? `⚠ ${days}d` : `${days}d`;
            }
        }

        refresh();
        window.setInterval(refresh, 60000);
        document.addEventListener("visibilitychange", function() {
            if (!document.hidden) refresh();
        });
    });

    document.addEventListener("keydown", function(event) {
        if (event.key === "Escape") {
            closeSidebar();
        }
    });

    window.addEventListener("resize", function() {
        closeSidebar();
        applySavedDesktopState();
    });
});
