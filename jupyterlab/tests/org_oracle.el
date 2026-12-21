;;; org_oracle.el --- Org ground truth for the plugin tests -*- no-byte-compile: t -*-
;;; Ground truth from a real Org: for every src block Org itself parses,
;;; print as JSON the language, the body Babel would execute, whether Babel
;;; would evaluate it, and the resolved header arguments that matter to
;;; Jupyter.  Usage: emacs -Q --batch [-L ORG-LISP-DIR] -l org_oracle.el FILE
(require 'org)
(require 'ob-core)
(require 'json)
(let (blocks)
  (with-temp-buffer
    (insert-file-contents (car command-line-args-left))
    (org-mode)
    (org-element-map (org-element-parse-buffer) 'src-block
      (lambda (b)
        (save-excursion
          (goto-char (org-element-property :begin b))
          (let* ((info (org-babel-get-src-block-info 'no-eval))
                 (params (nth 2 info)))
            (push (list (cons 'lang (or (nth 0 info) ""))
                        (cons 'value (string-trim-right (or (nth 1 info) "") "\n"))
                        ;; Babel's own rules: COMMENT subtrees and :eval no/never
                        (cons 'runs (if (or (org-in-commented-heading-p)
                                            (member (cdr (assq :eval params))
                                                    '("no" "never")))
                                        :json-false t))
                        (cons 'kernel (let ((k (cdr (assq :kernel params))))
                                        (and k (format "%s" k))))
                        (cons 'var (if (seq-some (lambda (p) (and (eq (car p) :var) (cdr p))) params)
                                       t :json-false))
                        (cons 'prologue (if (or (cdr (assq :prologue params))
                                                (cdr (assq :epilogue params)))
                                            t :json-false))
                        (cons 'noweb (if (org-babel-noweb-p params :eval) t :json-false))
                        (cons 'results (or (cdr (assq :results params)) ""))
                        (cons 'file (let ((f (cdr (assq :file params)))) (and f (format "%s" f)))))
                  blocks))))))
  (princ (json-encode (vconcat (nreverse blocks)))))
(setq command-line-args-left nil)
