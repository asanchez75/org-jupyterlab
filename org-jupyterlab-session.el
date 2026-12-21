;;; org-jupyterlab-session.el --- One kernel shared by Emacs and JupyterLab -*- lexical-binding: t -*-

;; Copyright (C) 2026 Adam Sanchez
;; SPDX-License-Identifier: MIT

;; This file is not part of GNU Emacs.

;;; Commentary:

;; An Org file runs its blocks in its workspace's kernel with:
;;
;;   #+PROPERTY: header-args:jupyter-python :session (org-jupyterlab-session) :kernel python3 :async yes
;;
;; `org-jupyterlab-session' returns /jpy:localhost#PORT:PATH for the
;; workspace containing the file, and makes emacs-jupyter connect to the
;; kernel JupyterLab uses for that file (the server's session for its path,
;; created if the file is not open in the browser yet).  So `C-c C-c' in
;; Emacs and Shift+Enter in the browser share variables.
;;
;; When a block runs and no workspace contains the file, it asks which
;; folder to serve and starts it.  Outside execution (completion, eldoc) it
;; starts nothing.

;;; Code:

(require 'org-jupyterlab)
(require 'org-jupyterlab-server)
(require 'cl-lib)
(require 'jupyter-server)
(require 'jupyter-tramp)
(require 'ob-jupyter)

(defvar org-babel-current-src-block-location)

(defun org-jupyterlab--session-name (port path)
  "The :session for PATH, relative to the root of the server on PORT."
  (format "/jpy:localhost#%d:%s" port path))

(defun org-jupyterlab--server (ws)
  "The emacs-jupyter server object of workspace WS, with its token.
emacs-jupyter keeps one object per URL, so setting the token here means
it never asks for one."
  (let ((server (jupyter-server :url (org-jupyterlab--url ws))))
    (oset server auth `(("Authorization" . ,(concat "token " (plist-get (cdr ws) :token)))))
    server))

(defun org-jupyterlab--lab-kernel (ws path kernel)
  "Return the ID of JupyterLab's kernel for PATH in WS.
Create its session, with a KERNEL kernel, if there is none."
  (let* ((server (org-jupyterlab--server ws))
         (session (cl-find path (append (jupyter-api-request server "GET" "api" "sessions") nil)
                           :key (lambda (s) (plist-get s :path)) :test #'equal)))
    (plist-get
     (plist-get (or session
                    (jupyter-api-request server "POST" "api" "sessions"
                                         :path path :type "notebook"
                                         :name (file-name-nondirectory path)
                                         :kernel (list :name kernel)))
                :kernel)
     :id)))

;;;###autoload
(defun org-jupyterlab-session (&optional kernel)
  "The :session of the current Org file: its workspace's kernel for the file.
KERNEL is the kernel to start if the file has none yet; it defaults to
`org-jupyterlab-default-kernel'."
  (let* ((file (or (buffer-file-name (buffer-base-buffer))
                   (user-error "org-jupyterlab: the Org buffer has no file")))
         (executing (bound-and-true-p org-babel-current-src-block-location))
         (ws (or (org-jupyterlab--workspace file)
                 (and executing
                      (org-jupyterlab-start-server
                       (org-jupyterlab--read-root
                        (format "Start a workspace for %s: " (file-name-nondirectory file))
                        file)))))
         (path (if ws (file-relative-name file (car ws)) (file-name-nondirectory file)))
         (session (org-jupyterlab--session-name (if ws (plist-get (cdr ws) :port) 0) path)))
    (when (and ws executing)
      (let* ((server (org-jupyterlab--server ws))
             (id (org-jupyterlab--lab-kernel ws path (or kernel org-jupyterlab-default-kernel))))
        (unless (equal id (jupyter-server-kernel-id-from-name server path))
          ;; The browser's kernel for this file changed (or is new): forget
          ;; any Emacs client of the old one, then name the current one so
          ;; that ob-jupyter connects to it instead of starting its own.
          (maphash (lambda (key _client)
                     (when (string-prefix-p (concat session "-") key)
                       (remhash key org-babel-jupyter-session-clients)))
                   org-babel-jupyter-session-clients)
          (jupyter-server-name-kernel server id path)))
      (when org-jupyterlab-auto-revert
        (auto-revert-mode 1)))
    session))

(provide 'org-jupyterlab-session)
;;; org-jupyterlab-session.el ends here
