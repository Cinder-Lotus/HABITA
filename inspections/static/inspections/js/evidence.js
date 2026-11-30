// Step 3 enhancements (SPEC-E3, section 15). Everything here is optional:
// without JavaScript the forms post normally and the server shows the results.
// - local previews of the chosen files, labeled as not saved yet;
// - upload states (uploading with progress, validating and storing, result) and a
//   lock on continuing or leaving while an upload is pending;
// - the network-failure message when the request could not be completed;
// - a controlled message when a saved video cannot be played.
(function () {
  "use strict";

  var PREVIEW_LABEL = "Vista previa local: aún no guardada";
  var objectUrls = new WeakMap();

  function uploadForm(element) {
    return element && element.closest ? element.closest("[data-evidence-upload]") : null;
  }

  function releasePreviews(list) {
    (objectUrls.get(list) || []).forEach(function (url) {
      URL.revokeObjectURL(url);
    });
    objectUrls.set(list, []);
    list.replaceChildren();
  }

  function previewItem(file, list) {
    var item = document.createElement("li");
    item.className = "grid min-w-0 gap-1 rounded-lg border border-dashed border-field-line p-2 text-sm";
    var isImage = file.type.indexOf("image/") === 0;
    var isVideo = file.type.indexOf("video/") === 0;
    if (isImage || isVideo) {
      var url = URL.createObjectURL(file);
      objectUrls.get(list).push(url);
      var media = document.createElement(isImage ? "img" : "video");
      media.src = url;
      media.className = "w-full rounded object-contain";
      if (isImage) {
        media.alt = PREVIEW_LABEL + ": " + file.name;
      } else {
        media.muted = true;
        media.setAttribute("aria-label", PREVIEW_LABEL + ": " + file.name);
      }
      item.appendChild(media);
    }
    var caption = document.createElement("p");
    caption.className = "wrap-anywhere text-muted";
    caption.textContent = PREVIEW_LABEL + " · " + file.name;
    item.appendChild(caption);
    return item;
  }

  document.addEventListener("change", function (event) {
    var form = uploadForm(event.target);
    if (!form || event.target.type !== "file") {
      return;
    }
    var list = form.querySelector("[data-local-previews]");
    releasePreviews(list);
    form.querySelectorAll("input[type=file]").forEach(function (input) {
      Array.prototype.forEach.call(input.files, function (file) {
        list.appendChild(previewItem(file, list));
      });
    });
  });

  // Upload states (TA9): "uploading" with progress, then "validating and storing" once the server has
  // every byte, then the server's own result, focused. While any upload is pending, continuing to the
  // next step is disabled and leaving the page asks first: an aborted upload saves nothing.
  var UPLOADING = "Subiendo los archivos… No salgas de esta página.";
  var PROCESSING = "Validando y guardando en el servidor… No salgas de esta página.";
  var pending = 0;

  function setContinueLocked(locked) {
    document.querySelectorAll("form[data-evidence-continue] button[type=submit]").forEach(function (button) {
      button.disabled = locked;
    });
  }

  function showStatus(form, text, percent) {
    var status = form.querySelector("[data-upload-status]");
    var bar = form.querySelector("[data-upload-progress]");
    status.hidden = false;
    form.querySelector("[data-upload-status-text]").textContent = text;
    if (percent === null) {
      bar.removeAttribute("value"); // indeterminate: the browser shows activity without a fake number
    } else {
      bar.value = percent;
    }
  }

  function focusOutcome(form) {
    var target = document.querySelector(form.getAttribute("hx-target"));
    var outcome = target && target.querySelector("[data-upload-outcome]");
    if (outcome) {
      outcome.focus();
    }
  }

  document.addEventListener("htmx:beforeRequest", function (event) {
    var form = uploadForm(event.detail.elt);
    if (!form || !event.detail.xhr) {
      return;
    }
    var xhr = event.detail.xhr;
    form.querySelector("[data-network-error]").hidden = true;
    showStatus(form, UPLOADING, null);
    pending += 1;
    setContinueLocked(true);
    xhr.upload.addEventListener("progress", function (progress) {
      if (progress.lengthComputable) {
        showStatus(form, UPLOADING, Math.round((progress.loaded / progress.total) * 100));
      }
    });
    xhr.upload.addEventListener("load", function () {
      showStatus(form, PROCESSING, null);
    });
    xhr.addEventListener("loadend", function () {
      pending = Math.max(pending - 1, 0);
      setContinueLocked(pending > 0);
      window.setTimeout(function () {
        focusOutcome(form);
      }, 0);
    });
  });

  document.addEventListener("htmx:sendError", function (event) {
    var form = uploadForm(event.detail.elt);
    if (form) {
      form.querySelector("[data-upload-status]").hidden = true;
      form.querySelector("[data-network-error]").hidden = false;
    }
  });

  window.addEventListener("beforeunload", function (event) {
    if (pending > 0) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  // Media errors do not bubble: listen in the capture phase.
  document.addEventListener(
    "error",
    function (event) {
      var video = event.target;
      if (video.matches && video.matches("[data-evidence-video]")) {
        var message = video.parentElement.querySelector("[data-playback-error]");
        if (message) {
          message.hidden = false;
        }
      }
    },
    true
  );
})();
