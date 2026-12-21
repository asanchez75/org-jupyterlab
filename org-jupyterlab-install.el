;;; org-jupyterlab-install.el --- Install JupyterLab and jupyter-org with uv -*- lexical-binding: t -*-

;; Copyright (C) 2026 Adam Sanchez
;; SPDX-License-Identifier: MIT

;; This file is not part of GNU Emacs.

;;; Commentary:

;; Installs JupyterLab, ipykernel (the python3 kernel), the jupyter-org
;; release whose version is `org-jupyterlab-version' (its wheel, from the
;; GitHub release) and `org-jupyterlab-extra-packages' into the uv
;; environment `org-jupyterlab-venv', creating it if needed.  The install
;; runs in the background; its log is in *org-jupyterlab-install*.

;;; Code:

(require 'org-jupyterlab)
(require 'seq)

(defconst org-jupyterlab--install-buffer "*org-jupyterlab-install*")

(defvar org-jupyterlab--installing nil
  "Non-nil while an install runs.")

(defun org-jupyterlab--venv ()
  "The virtual environment directory, absolute; ask for it (and save it) if unset."
  (unless org-jupyterlab-venv
    (org-jupyterlab-choose-environment))
  ;; Programs get it as an argument: no shell expands "~" for them.
  (directory-file-name (expand-file-name org-jupyterlab-venv)))

;;;###autoload
(defun org-jupyterlab-choose-environment ()
  "Choose the uv virtual environment for JupyterLab, and save the choice.
It is created on first use if it does not exist."
  (interactive)
  (let* ((default (file-name-as-directory
                   (expand-file-name (or org-jupyterlab-venv (getenv "VIRTUAL_ENV")
                                         "~/.venvs/jupyterlab"))))
         (dir (read-directory-name
               "uv virtual environment for JupyterLab (created if missing): "
               default default)))
    (customize-save-variable 'org-jupyterlab-venv
                             (directory-file-name (expand-file-name dir)))
    (message "org-jupyterlab: using %s" org-jupyterlab-venv)))

(defun org-jupyterlab--program (name venv)
  "Path of program NAME in the virtual environment VENV."
  (if (eq system-type 'windows-nt)
      (expand-file-name (concat "Scripts/" name ".exe") venv)
    (expand-file-name (concat "bin/" name) venv)))

(defun org-jupyterlab--wheel-url (version)
  "URL of the jupyter-org wheel of VERSION, on its GitHub release."
  (format "https://github.com/asanchez75/org-jupyterlab/releases/download/v%s/jupyter_org-%s-py3-none-any.whl"
          version version))

(defun org-jupyterlab--dist-info-version (dir)
  "Version in DIR, a jupyter_org-VERSION.dist-info directory, or nil."
  (when (string-match "jupyter_org-\\([^-/\\]+\\)\\.dist-info/?\\'" dir)
    (match-string 1 dir)))

(defun org-jupyterlab--installed-version (venv)
  "Version of jupyter-org installed in VENV, or nil."
  (seq-some #'org-jupyterlab--dist-info-version
            (mapcan (lambda (glob) (file-expand-wildcards (expand-file-name glob venv)))
                    '("lib/python3*/site-packages/jupyter_org-*.dist-info"
                      "Lib/site-packages/jupyter_org-*.dist-info"))))

(defun org-jupyterlab-installed-p (venv)
  "Non-nil if VENV has JupyterLab and the jupyter-org of this package's version."
  (and (file-executable-p (org-jupyterlab--program "jupyter-lab" venv))
       (equal (org-jupyterlab--installed-version venv) org-jupyterlab-version)))

(defun org-jupyterlab--install-commands (venv)
  "The commands that install everything into VENV, each a list of strings."
  (let ((python (org-jupyterlab--program "python" venv)))
    (append
     (unless (file-executable-p python)
       (list (list "uv" "venv" venv)))
     (list (append (list "uv" "pip" "install" "--python" python
                         "jupyterlab>=4.7" "ipykernel"
                         (org-jupyterlab--wheel-url org-jupyterlab-version))
                   org-jupyterlab-extra-packages)))))

(defun org-jupyterlab--run (commands buffer done)
  "Run COMMANDS one after the other, logging to BUFFER.
Call DONE with t if they all succeed, else with nil."
  (if (null commands)
      (funcall done t)
    (with-current-buffer buffer
      (goto-char (point-max))
      (insert "$ " (mapconcat #'shell-quote-argument (car commands) " ") "\n"))
    (let ((process-environment (cons "NO_COLOR=1" process-environment)))
      (make-process
     :name "org-jupyterlab-install"
     :buffer buffer
     :command (car commands)
     :noquery t
     :sentinel (lambda (proc _event)
                 (when (memq (process-status proc) '(exit signal))
                   (if (zerop (process-exit-status proc))
                       (org-jupyterlab--run (cdr commands) buffer done)
                     (funcall done nil))))))))

;;;###autoload
(defun org-jupyterlab-install (&optional then)
  "Install JupyterLab and jupyter-org into the environment, in the background.
Do nothing if they are installed.  Call THEN with no argument once they are."
  (interactive)
  (let ((venv (org-jupyterlab--venv)))
    (cond
     ((org-jupyterlab-installed-p venv)
      (if then
          (funcall then)
        (message "org-jupyterlab: jupyter-org %s is installed in %s"
                 org-jupyterlab-version venv)))
     ((not (executable-find "uv"))
      (user-error "org-jupyterlab: uv not found, see https://docs.astral.sh/uv/"))
     (org-jupyterlab--installing
      (message "org-jupyterlab: an install is running, see %s"
               org-jupyterlab--install-buffer))
     (t
      (setq org-jupyterlab--installing t)
      (message "org-jupyterlab: installing jupyter-org %s into %s in the background..."
               org-jupyterlab-version venv)
      (org-jupyterlab--run
       (org-jupyterlab--install-commands venv)
       (get-buffer-create org-jupyterlab--install-buffer)
       (lambda (ok)
         (setq org-jupyterlab--installing nil)
         (if (and ok (org-jupyterlab-installed-p venv))
             (progn (message "org-jupyterlab: installed jupyter-org %s into %s"
                             org-jupyterlab-version venv)
                    (when then (funcall then)))
           (message "org-jupyterlab: install failed, see %s"
                    org-jupyterlab--install-buffer))))))))

(provide 'org-jupyterlab-install)
;;; org-jupyterlab-install.el ends here
