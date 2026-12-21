;;; org-jupyterlab.el --- Org files as JupyterLab notebooks, sharing Emacs's kernel -*- lexical-binding: t -*-

;; Copyright (C) 2026 Adam Sanchez

;; Author: Adam Sanchez
;; Version: 0.1.4
;; Package-Requires: ((emacs "29.1") (jupyter "1.0") (org "9.6"))
;; Keywords: outlines, processes, tools
;; URL: https://github.com/asanchez75/org-jupyterlab
;; SPDX-License-Identifier: MIT

;; This file is not part of GNU Emacs.

;;; Commentary:

;; The Emacs side of jupyter-org, the JupyterLab plugin that opens Org
;; files as notebooks (the Org file is the notebook: no .ipynb).
;;
;; - `org-jupyterlab-install' installs JupyterLab and the jupyter-org
;;   release matching this package into a uv virtual environment.
;; - `org-jupyterlab-start' serves a folder with its own JupyterLab server
;;   (a "workspace"): its own port, and a token Emacs generates.
;; - `:session (org-jupyterlab-session)' in an Org file's header arguments
;;   makes `C-c C-c' run blocks in the kernel JupyterLab uses for that file,
;;   so Emacs and the browser share variables.
;; - `org-jupyterlab-open-in-lab' opens the current file in the browser.
;; - `org-jupyterlab-insert-header' inserts that header.
;;
;; Loading this package changes nothing: commands load what they need.

;;; Code:

(defgroup org-jupyterlab nil
  "Org files as JupyterLab notebooks (jupyter-org), sharing Emacs's kernel."
  :group 'org
  :link '(url-link "https://github.com/asanchez75/org-jupyterlab"))

(defconst org-jupyterlab-version "0.1.4"
  "Version of this package, and of the jupyter-org release it installs.
The two are released together, from the same repository.")

(defcustom org-jupyterlab-venv nil
  "The uv virtual environment holding JupyterLab and jupyter-org.
nil means ask on first use, then save the answer with Customize.
Created with uv if it does not exist."
  :type '(choice (const :tag "Ask on first use" nil) directory))

(defcustom org-jupyterlab-extra-packages nil
  "Extra Python packages installed into the environment (pip requirements)."
  :type '(repeat string))

(defcustom org-jupyterlab-first-port 8888
  "First port tried for a new workspace server."
  :type 'natnum)

(defcustom org-jupyterlab-start-timeout 60
  "Seconds to wait for a new server to answer."
  :type 'natnum)

(defcustom org-jupyterlab-default-kernel "python3"
  "Kernel started for a file that has no kernel in its workspace yet."
  :type 'string)

(defcustom org-jupyterlab-auto-revert t
  "Non-nil: revert the Org buffer when JupyterLab saves the file.
Turns on `auto-revert-mode' in a buffer whose blocks run in a workspace
kernel, or that is opened in JupyterLab."
  :type 'boolean)

(defconst org-jupyterlab--header-re
  "^#\\+PROPERTY:[ \t]+header-args:jupyter-python"
  "Matches a line that sets jupyter-python header arguments.")

(declare-function org-mode-restart "org")

;;;###autoload
(defun org-jupyterlab-insert-header (title)
  "Insert, at the top of this Org file, a header for a JupyterLab notebook.
TITLE defaults to the file name.  The header makes jupyter-python blocks
run in the file's workspace kernel (`org-jupyterlab-session').  Does
nothing if the file already sets jupyter-python header arguments."
  (interactive
   (list (read-string "Title: "
                      (when buffer-file-name
                        (capitalize (replace-regexp-in-string
                                     "[-_]" " " (file-name-base buffer-file-name)))))))
  (if (save-excursion
        (goto-char (point-min))
        (re-search-forward org-jupyterlab--header-re nil t))
      (message "org-jupyterlab: this file already has jupyter-python header arguments")
    (save-excursion
      (goto-char (point-min))
      (insert "#+TITLE: " title "\n"
              "#+AUTHOR: " user-full-name "\n"
              "#+DATE: " (format-time-string "%Y-%m-%d") "\n"
              "#+PROPERTY: header-args:jupyter-python :session (org-jupyterlab-session)"
              " :kernel " org-jupyterlab-default-kernel " :async yes\n"
              (if (eobp) "" "\n")))
    ;; Make Org read the new #+PROPERTY line.
    (when (derived-mode-p 'org-mode)
      (org-mode-restart))))


(provide 'org-jupyterlab)
;;; org-jupyterlab.el ends here
