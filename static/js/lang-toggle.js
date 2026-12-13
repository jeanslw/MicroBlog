/* One-click language toggle: click once for Chinese, once for English, back and forth (no dropdown).
 * The target language and redirect URL are injected by base.html via data-next-lang / data-url. */
(function () {
    'use strict';

    var btn = document.getElementById('langToggleBtn');
    if (!btn) return;

    var next = btn.getAttribute('data-next-lang') || 'en';
    var url = btn.getAttribute('data-url') || '';
    var tokenMeta = document.querySelector('meta[name="csrf-token"]');

    // Switching language rewrites the session, so it must be a POST carrying a CSRF token:
    // CSRFProtect only intercepts POST/PUT/DELETE/PATCH; GET is unprotected,
    // and an external site could use <img src=".../set_lang/en"> to change a visitor's language preference cross-site
    btn.addEventListener('click', function () {
        if (!url) return;
        var form = document.createElement('form');
        form.method = 'POST';
        form.action = url.replace('__LANG__', next);
        if (tokenMeta) {
            var input = document.createElement('input');
            input.type = 'hidden';
            input.name = 'csrf_token';
            input.value = tokenMeta.getAttribute('content');
            form.appendChild(input);
        }
        document.body.appendChild(form);
        form.submit();
    });
})();
