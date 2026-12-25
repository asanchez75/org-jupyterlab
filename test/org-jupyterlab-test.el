;;; org-jupyterlab-test.el --- Tests for org-jupyterlab -*- lexical-binding: t -*-

;;; Commentary:

;; emacs -Q --batch -L . -L test -f package-initialize -l org-jupyterlab-test \
;;   -f ert-run-tests-batch-and-exit
;;
;; The tests marked :server start a real JupyterLab: they run when
;; ORG_JUPYTERLAB_TEST_VENV names an environment where `org-jupyterlab-install'
;; has installed this version, and are skipped otherwise.

;;; Code:

(require 'ert)
(require 'lisp-mnt)
(require 'org-jupyterlab)
(require 'org-jupyterlab-install)
(require 'org-jupyterlab-server)

(defconst org-jupyterlab-test--dir
  (file-name-directory (or load-file-name buffer-file-name)))

;;; Version

(ert-deftest org-jupyterlab-test-version-matches-header ()
  (should (equal org-jupyterlab-version
                 (with-temp-buffer
                   (insert-file-contents
                    (expand-file-name "../org-jupyterlab.el" org-jupyterlab-test--dir))
                   (lm-version)))))

(ert-deftest org-jupyterlab-test-version-matches-python-package ()
  ;; Released together: the package installs the jupyter-org of its version.
  (should (equal org-jupyterlab-version
                 (with-temp-buffer
                   (insert-file-contents
                    (expand-file-name "../jupyterlab/pyproject.toml" org-jupyterlab-test--dir))
                   (re-search-forward "^version = \"\\([^\"]+\\)\"")
                   (match-string 1)))))

;;; Install

(ert-deftest org-jupyterlab-test-wheel-url ()
  (should (equal (org-jupyterlab--wheel-url "1.2.3")
                 "https://github.com/asanchez75/org-jupyterlab/releases/download/v1.2.3/jupyter_org-1.2.3-py3-none-any.whl")))

(ert-deftest org-jupyterlab-test-dist-info-version ()
  (should (equal (org-jupyterlab--dist-info-version
                  "/v/lib/python3.12/site-packages/jupyter_org-0.1.4.dist-info")
                 "0.1.4"))
  (should (equal (org-jupyterlab--dist-info-version
                  "C:/v/Lib/site-packages/jupyter_org-0.2.0rc1.dist-info/")
                 "0.2.0rc1"))
  (should-not (org-jupyterlab--dist-info-version
               "/v/lib/python3.12/site-packages/jupyter_server-2.0.dist-info")))

(ert-deftest org-jupyterlab-test-installed-version ()
  (let ((venv (make-temp-file "org-jupyterlab-venv" t)))
    (unwind-protect
        (progn
          (should-not (org-jupyterlab--installed-version venv))
          (make-directory (expand-file-name
                           "lib/python3.12/site-packages/jupyter_org-9.9.9.dist-info" venv)
                          t)
          (should (equal (org-jupyterlab--installed-version venv) "9.9.9"))
          ;; No jupyter-lab, and not this package's version.
          (should-not (org-jupyterlab-installed-p venv)))
      (delete-directory venv t))))

(ert-deftest org-jupyterlab-test-install-commands ()
  (let ((org-jupyterlab-extra-packages '("numpy"))
        (venv (expand-file-name "no-such-venv" temporary-file-directory)))
    (should (equal (org-jupyterlab--install-commands venv)
                   `(("uv" "venv" ,venv)
                     ("uv" "pip" "install" "--python"
                      ,(org-jupyterlab--program "python" venv)
                      "jupyterlab>=4.7" "ipykernel"
                      ,(org-jupyterlab--wheel-url org-jupyterlab-version)
                      "numpy"))))))

;;; Workspaces

(ert-deftest org-jupyterlab-test-venv-is-expanded ()
  ;; uv gets it as an argument, with no shell to expand "~".
  (let ((org-jupyterlab-venv "~/some-venv/"))
    (should (equal (org-jupyterlab--venv) (expand-file-name "~/some-venv")))))

(ert-deftest org-jupyterlab-test-innermost ()
  (let ((roots '("/a/" "/a/b/" "/c/")))
    (should (equal (org-jupyterlab--innermost "/a/b/x.org" roots) "/a/b/"))
    (should (equal (org-jupyterlab--innermost "/a/x.org" roots) "/a/"))
    ;; A directory name, not a string prefix: /a/bc is not in /a/b/.
    (should (equal (org-jupyterlab--innermost "/a/bc/x.org" roots) "/a/"))
    (should-not (org-jupyterlab--innermost "/d/x.org" roots))))

(ert-deftest org-jupyterlab-test-token ()
  (let ((a (org-jupyterlab--token)) (b (org-jupyterlab--token)))
    (should (string-match-p "\\`[0-9a-f]\\{64\\}\\'" a))
    (should-not (equal a b))))

(ert-deftest org-jupyterlab-test-port-free-p ()
  (let ((server (make-network-process :name "org-jupyterlab-test" :server t
                                      :host "127.0.0.1" :service t :noquery t)))
    (unwind-protect
        (should-not (org-jupyterlab--port-free-p (process-contact server :service)))
      (delete-process server))))

(ert-deftest org-jupyterlab-test-insert-header ()
  (with-temp-buffer
    (insert "* Notes\n")
    (org-jupyterlab-insert-header "T")
    (goto-char (point-min))
    (should (looking-at "#\\+TITLE: T\n"))
    (should (search-forward ":session (org-jupyterlab-session) :kernel python3" nil t))
    (should (search-forward "\n\n* Notes" nil t))
    ;; A second call changes nothing.
    (let ((text (buffer-string)))
      (org-jupyterlab-insert-header "T")
      (should (equal (buffer-string) text)))))

;;; With a real server

(ert-deftest org-jupyterlab-test-server-and-session ()
  :tags '(:server)
  (skip-unless (let ((venv (getenv "ORG_JUPYTERLAB_TEST_VENV")))
                 (and venv (org-jupyterlab-installed-p venv))))
  (let* ((org-jupyterlab-venv (getenv "ORG_JUPYTERLAB_TEST_VENV"))
         (org-jupyterlab-first-port 18888)
         (root (file-name-as-directory (make-temp-file "org-jupyterlab-root" t)))
         (file (expand-file-name "sub/n.org" root))
         ;; A program on the first port: the server takes the next one.
         (squatter (make-network-process :name "org-jupyterlab-squatter" :server t
                                         :host "127.0.0.1" :service 18888 :noquery t))
         ws)
    (unwind-protect
        (progn
          (make-directory (file-name-directory file) t)
          (write-region "#+begin_src jupyter-python\n1\n#+end_src\n" nil file)
          (setq ws (org-jupyterlab-start-server root))
          (should (org-jupyterlab--up-p ws))
          (should (> (plist-get (cdr ws) :port) 18888))
          (should (eq (org-jupyterlab-start-server root) ws))  ; reused
          (should (eq (org-jupyterlab--workspace file) ws))
          ;; The wrong token is refused.
          (should-not (org-jupyterlab--up-p
                       (cons root (plist-put (copy-sequence (cdr ws)) :token "wrong"))))
          (require 'org-jupyterlab-session)
          (let ((id (org-jupyterlab--lab-kernel ws "sub/n.org" "python3")))
            (should (stringp id))
            ;; The same session, not a second kernel.
            (should (equal id (org-jupyterlab--lab-kernel ws "sub/n.org" "python3"))))
          (with-current-buffer (find-file-noselect file)
            (unwind-protect
                (let ((org-babel-current-src-block-location (point-min)))
                  (should (equal (org-jupyterlab-session)
                                 (format "/jpy:localhost#%d:sub/n.org"
                                         (plist-get (cdr ws) :port)))))
              (kill-buffer)))
          ;; Org may evaluate :session before it says that a block runs:
          ;; the token and the kernel must be set when the session opens.
          (let* ((file (expand-file-name "late.org" root))
                 (server (org-jupyterlab--server ws))
                 session args)
            (oset server auth 'ask)
            (write-region "" nil file)
            (with-current-buffer (find-file-noselect file)
              (unwind-protect
                  (progn
                    (setq session (org-jupyterlab-session))
                    (should (eq (oref server auth) 'ask))
                    (setq args (org-jupyterlab--before-initiate
                                (list session '((:kernel . "python")))))
                    (should (equal (car args) session)))
                (kill-buffer)))
            (should (consp (oref server auth)))
            (should (equal (jupyter-server-kernel-id-from-name server "late.org")
                           (org-jupyterlab--lab-kernel ws "late.org" "python3")))))
      (delete-process squatter)
      (when ws
        (org-jupyterlab-stop root)
        (let ((deadline (+ (float-time) 30)))
          (while (and (org-jupyterlab--live-p ws) (< (float-time) deadline))
            (accept-process-output nil 0.2)))
        (should-not (org-jupyterlab--live-p ws))
        (should-not (assoc root org-jupyterlab--workspaces)))
      (delete-directory root t))))

(provide 'org-jupyterlab-test)
;;; org-jupyterlab-test.el ends here
