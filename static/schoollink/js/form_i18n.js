/* Form widgets sometimes produce labels outside the Django template catalog.
   Apply only to UI chrome; never rewrite displayed student or school records. */
document.addEventListener("DOMContentLoaded", function () {
    if (!document.documentElement.lang.toLowerCase().startsWith("sw")) return;
    const dictionary = window.SchoolLinkSwahiliTerms || {};

    function translated(text) {
        const clean = text.trim();
        return Object.prototype.hasOwnProperty.call(dictionary, clean) ? dictionary[clean] : null;
    }

    function translateText(element) {
        Array.from(element.childNodes).forEach(function (node) {
            if (node.nodeType !== Node.TEXT_NODE) return;
            const replacement = translated(node.nodeValue);
            if (!replacement) return;
            const leading = node.nodeValue.match(/^\s*/)[0];
            const trailing = node.nodeValue.match(/\s*$/)[0];
            node.nodeValue = leading + replacement + trailing;
        });
    }

    document.querySelectorAll('.sl-page label, .sl-page .form-label, .sl-page .form-text, .sl-page .helptext, .sl-public-onboarding label, .sl-public-onboarding .form-label, .sl-public-onboarding .form-text, .sl-public-onboarding .helptext').forEach(translateText);
    document.querySelectorAll('.sl-page input[placeholder], .sl-page textarea[placeholder], .sl-page select[title], .sl-public-onboarding input[placeholder], .sl-public-onboarding textarea[placeholder], .sl-public-onboarding select[title]').forEach(function (element) {
        ['placeholder', 'title'].forEach(function (attribute) {
            const value = element.getAttribute(attribute);
            if (!value) return;
            const replacement = translated(value);
            if (replacement) element.setAttribute(attribute, replacement);
        });
    });
    // Translate fixed enumeration options (string keys), not numeric-ID records.
    document.querySelectorAll('.sl-page select option, .sl-public-onboarding select option').forEach(function (option) {
        if (/^\d+$/.test(option.value)) return;
        translateText(option);
    });
});
