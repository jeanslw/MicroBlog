/**
 * Background-style switcher. The default style comes from admin SiteSetting.bg_style
 * (base.html outputs it on body[data-bg]); visitors can temporarily switch and persist
 * the choice in localStorage (key: blog-bg-style), taking precedence over the admin default.
 * The toggle button supports mouse/touch dragging; its position is persisted in
 * localStorage (key: blog-bg-switcher-pos).
 */
(function () {
    'use strict';

    var STORAGE_KEY = 'blog-bg-style';
    var POS_KEY = 'blog-bg-switcher-pos';
    var DEFAULT_STYLE = document.body.getAttribute('data-bg') || 'bg1';
    var SUPPORTED = [];

    document.querySelectorAll('.theme-swatch').forEach(function (btn) {
        SUPPORTED.push(btn.getAttribute('data-theme'));
    });

    var switcher = document.getElementById('themeSwitcher');
    var toggle = document.getElementById('themeToggle');
    var panel = document.getElementById('themePanel');

    // ---------- drag position ----------
    var DEFAULT_POS = { right: 20, bottom: 20 };
    var BTN_SIZE = 46; // keep in sync with .theme-toggle size in CSS
    var DRAG_THRESHOLD = 6; // movement beyond this many pixels counts as a drag, not a click

    var pos = loadPos() || Object.assign({}, DEFAULT_POS);
    var dragging = false;
    var dragMoved = false;
    var startX = 0;
    var startY = 0;
    var startRight = 0;
    var startBottom = 0;

    function loadPos() {
        try {
            var raw = localStorage.getItem(POS_KEY);
            if (raw) {
                var p = JSON.parse(raw);
                if (typeof p.right === 'number' && typeof p.bottom === 'number') {
                    return p;
                }
            }
        } catch (e) { /* ignore in private mode */ }
        return null;
    }

    function savePos() {
        try {
            localStorage.setItem(POS_KEY, JSON.stringify(pos));
        } catch (e) { /* ignore in private mode */ }
    }

    function clampPos() {
        var vw = window.innerWidth;
        var vh = window.innerHeight;
        pos.right = Math.max(8, Math.min(vw - BTN_SIZE - 8, pos.right));
        pos.bottom = Math.max(8, Math.min(vh - BTN_SIZE - 8, pos.bottom));
    }

    function applyPos() {
        if (!switcher) return;
        clampPos();
        switcher.style.right = pos.right + 'px';
        switcher.style.bottom = pos.bottom + 'px';
        updatePanelDir();
    }

    // Panel direction adapts: when the button is in the left half of the screen the panel opens to the right, otherwise left
    function updatePanelDir() {
        if (!panel) return;
        var centerX = window.innerWidth - pos.right - BTN_SIZE / 2;
        panel.classList.toggle('panel-right', centerX < window.innerWidth / 2);
    }

    function getPoint(e) {
        return e.touches ? e.touches[0] : e;
    }

    function onPointerDown(e) {
        var pt = getPoint(e);
        dragging = true;
        dragMoved = false;
        startX = pt.clientX;
        startY = pt.clientY;
        startRight = pos.right;
        startBottom = pos.bottom;
        if (toggle) toggle.classList.add('sw-dragging');
        // call preventDefault only for mouse events; preventing touchstart on touch devices suppresses the synthetic click that follows
        if (!e.touches) e.preventDefault();
    }

    function onPointerMove(e) {
        if (!dragging || !switcher) return;
        var pt = getPoint(e);
        var dx = pt.clientX - startX;
        var dy = pt.clientY - startY;
        if (!dragMoved && (Math.abs(dx) > DRAG_THRESHOLD || Math.abs(dy) > DRAG_THRESHOLD)) {
            dragMoved = true;
        }
        if (dragMoved) {
            pos.right = startRight - dx;
            pos.bottom = startBottom - dy;
            applyPos();
        }
        e.preventDefault();
    }

    function onPointerUp() {
        if (!dragging) return;
        dragging = false;
        if (toggle) toggle.classList.remove('sw-dragging');
        if (dragMoved) {
            savePos();
            // reset after a delay to avoid the click fired immediately on mouse-up opening the panel
            setTimeout(function () { dragMoved = false; }, 200);
        }
    }

    function currentStyle() {
        var saved = null;
        try {
            saved = localStorage.getItem(STORAGE_KEY);
        } catch (e) { /* ignore private-mode errors */ }
        if (saved && SUPPORTED.indexOf(saved) !== -1) {
            return saved;
        }
        return (SUPPORTED.indexOf(DEFAULT_STYLE) !== -1) ? DEFAULT_STYLE : 'bg1';
    }

    function applyStyle(name) {
        document.body.setAttribute('data-bg', name);
    }

    function setActive(name) {
        document.querySelectorAll('.theme-swatch').forEach(function (btn) {
            btn.classList.toggle('active', btn.getAttribute('data-theme') === name);
        });
    }

    function init() {
        var style = currentStyle();
        applyStyle(style);
        setActive(style);
        applyPos();

        if (!toggle || !panel) {
            return;
        }

        toggle.addEventListener('click', function () {
            if (dragMoved) return; // just finished dragging, ignore this click
            panel.hidden = !panel.hidden;
        });

        // collapse when clicking outside the panel
        document.addEventListener('click', function (ev) {
            if (!panel.hidden && !ev.target.closest('#themeSwitcher')) {
                panel.hidden = true;
            }
        });

        // dragging (mouse + touch)
        toggle.addEventListener('mousedown', onPointerDown);
        document.addEventListener('mousemove', onPointerMove);
        document.addEventListener('mouseup', onPointerUp);
        toggle.addEventListener('touchstart', onPointerDown, { passive: false });
        document.addEventListener('touchmove', onPointerMove, { passive: false });
        document.addEventListener('touchend', onPointerUp);
        document.addEventListener('touchcancel', onPointerUp);

        window.addEventListener('resize', function () {
            if (!dragging) applyPos();
        });

        document.querySelectorAll('.theme-swatch').forEach(function (btn) {
            btn.addEventListener('click', function () {
                var name = btn.getAttribute('data-theme');
                applyStyle(name);
                setActive(name);
                try {
                    localStorage.setItem(STORAGE_KEY, name);
                } catch (e) { /* fail silently in private mode */ }
                panel.hidden = true;
            });
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
