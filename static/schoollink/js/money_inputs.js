/* Comma-grouped school monetary entries. Server still validates the Decimal. */
(function () {
    "use strict";

    function grouped(raw) {
        const cleaned = raw.replace(/,/g, "");
        const match = cleaned.match(/^([+-]?)(\d*)(\.\d*)?$/);
        if (!match) return raw;
        const integer = match[2].replace(/\B(?=(\d{3})+(?!\d))/g, ",");
        return match[1] + integer + (match[3] || "");
    }

    function caretAfterFormatting(value, nonCommaBeforeCaret) {
        if (nonCommaBeforeCaret === 0) return 0;
        let seen = 0;
        for (let index = 0; index < value.length; index++) {
            if (value[index] !== ",") seen++;
            if (seen === nonCommaBeforeCaret) return index + 1;
        }
        return value.length;
    }

    function formatField(input, preserveCaret) {
        const original = input.value;
        const formatted = grouped(original);
        if (original === formatted) return;
        let caret = null;
        if (preserveCaret && document.activeElement === input && input.selectionStart !== null) {
            const position = input.selectionStart;
            caret = original.slice(0, position).replace(/,/g, "").length;
        }
        input.value = formatted;
        if (caret !== null) {
            const position = caretAfterFormatting(formatted, caret);
            input.setSelectionRange(position, position);
        }
    }

    function initialize(context) {
        context.querySelectorAll('input[data-money-input="true"]').forEach(function (input) {
            if (input.dataset.moneyReady === "1") return;
            input.dataset.moneyReady = "1";
            input.addEventListener("input", function () { formatField(input, true); });
            input.addEventListener("blur", function () { formatField(input, false); });
            formatField(input, false);
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", function () { initialize(document); });
    } else {
        initialize(document);
    }

    // Dynamic form rows may be added after DOM ready.
    document.addEventListener("schoollink:formrowschanged", function () { initialize(document); });
})();
