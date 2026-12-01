/* One shared enhancement for school-scoped <select> choices.
 * All options are rendered by Django's permission-checked/school-scoped forms;
 * the browser never fetches a global dataset or asks a cross-school endpoint.
 */
(function () {
  "use strict";

  function shouldEnhance(el) {
    if (!el || el.tomselect || el.disabled || el.multiple || el.size > 1) return false;
    if (el.matches("[data-no-search], .sl-no-search-select, [data-searchable='false']")) return false;
    if (el.matches(".sl-search-select, [data-searchable='true']")) return true;
    var count = Array.from(el.options).filter(function (option) {
      return option.value !== "";
    }).length;
    // School entities stay searchable even when a new school only has one or
    // two records. Other short Yes/No/Status selectors remain native.
    var entity = /(student|parent|guardian|class|stream|staff|teacher|invoice|subject|book|inventory|product|supplier|employee|driver|route|exam|academic_year|room)/i;
    return count >= 4 || (count > 0 && entity.test(el.name || el.id || ""));
  }

  function setDirection(control) {
    var wrapper = control.wrapper;
    var dropdown = control.dropdown;
    if (!wrapper || !dropdown) return;
    wrapper.classList.remove("sl-dropdown-up");
    var bounds = wrapper.getBoundingClientRect();
    var below = window.innerHeight - bounds.bottom;
    var above = bounds.top;
    var required = Math.min(dropdown.scrollHeight || 220, 232);
    if (below < required && above > below && above > 160) {
      wrapper.classList.add("sl-dropdown-up");
    }
  }

  function upgrade(el) {
    if (!shouldEnhance(el) || typeof window.TomSelect === "undefined") return;
    // Preserve original ordering (class/year ordering should not become A-Z).
    // TomSelect sends a native change event, so existing dependent filters run.
    new window.TomSelect(el, {
      create: false,
      maxItems: 1,
      maxOptions: 2000,
      allowEmptyOption: true,
      searchField: ["text"],
      openOnFocus: true,
      plugins: el.required ? [] : ["clear_button"],
      onDropdownOpen: function () {
        var control = this;
        window.requestAnimationFrame(function () { setDirection(control); });
      },
      onDropdownClose: function () {
        if (this.wrapper) this.wrapper.classList.remove("sl-dropdown-up");
      },
      onFocus: function () {
        // Begin every new search empty, without clearing the selected value.
        this.setTextboxValue("");
      },
      render: {
        no_results: function (data, escape) {
          return '<div class="no-results">No results for "' + escape(data.input) + '"</div>';
        }
      }
    });
  }

  function initialize() {
    if (typeof window.TomSelect === "undefined") return;
    document.querySelectorAll("select").forEach(upgrade);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initialize);
  } else {
    initialize();
  }
  document.addEventListener("schoollink:choices-updated", initialize);
})();
