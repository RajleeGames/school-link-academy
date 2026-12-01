/* Phase 17.2 — create a guardian while keeping all unsaved student fields. */
(function () {
  "use strict";
  var form = document.getElementById("slInlineParentForm");
  var parentSelect = document.getElementById("id_parent_guardian");
  var modal = document.getElementById("slAddParentModal");
  var errors = document.getElementById("slInlineParentErrors");
  var submit = document.getElementById("slInlineParentSubmit");
  if (!form || !parentSelect || !modal || !errors || !submit) return;

  function showErrors(data) {
    var lines = [];
    Object.keys(data || {}).forEach(function (field) {
      var label = form.querySelector('label[for="id_quick-' + field + '"]');
      var title = label ? label.textContent.trim().replace(/\*$/, "").trim() : field;
      (data[field] || []).forEach(function (issue) {
        lines.push(title + ": " + (issue.message || issue));
      });
    });
    errors.textContent = lines.join("\n") || form.dataset.saveError;
    errors.hidden = false;
  }

  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    if (submit.disabled) return;
    errors.hidden = true;
    errors.textContent = "";
    submit.disabled = true;
    var originalLabel = submit.textContent;
    submit.textContent = form.dataset.savingLabel;
    try {
      var response = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        credentials: "same-origin",
        headers: {"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
      });
      var data = await response.json().catch(function () { return null; });
      if (!response.ok || !data || !data.ok) {
        showErrors(data && data.errors ? data.errors : {
          error: [{message: form.dataset.saveError}],
        });
        return;
      }
      var id = String(data.id);
      var label = String(data.label);
      // TomSelect owns the enhanced selector; update that instance so both
      // the visible widget and the actual required <select> agree.
      if (parentSelect.tomselect) {
        parentSelect.tomselect.addOption({value: id, text: label});
        parentSelect.tomselect.setValue(id);
      } else {
        parentSelect.add(new Option(label, id, true, true));
        parentSelect.dispatchEvent(new Event("change", {bubbles: true}));
      }
      form.reset();
      form.querySelectorAll("select").forEach(function (select) {
        if (select.tomselect) select.tomselect.sync();
      });
      var instance = window.bootstrap && window.bootstrap.Modal.getInstance(modal);
      if (instance) instance.hide();
      var confirmation = document.getElementById("slInlineParentConfirmation");
      if (confirmation) {
        confirmation.textContent = form.dataset.parentSaved + " " + label;
        confirmation.hidden = false;
      }
    } catch (error) {
      showErrors({connection: [{message: form.dataset.connectionError}]});
    } finally {
      submit.disabled = false;
      submit.textContent = originalLabel;
    }
  });
})();
