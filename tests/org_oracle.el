;;; Print, as JSON, the language, the body Org Babel would execute, and
;;; whether Babel would evaluate it at all, for every src block of a file.  Usage: emacs -Q --batch -l org_oracle.el FILE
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
          (let ((info (org-babel-get-src-block-info 'no-eval)))
            (push (list (cons 'lang (or (nth 0 info) ""))
                        (cons 'value (string-trim-right (or (nth 1 info) "") "\n"))
                        ;; Babel's own rules: COMMENT subtrees and :eval no/never
                        (cons 'runs (if (or (org-in-commented-heading-p)
                                            (member (cdr (assq :eval (nth 2 info)))
                                                    '("no" "never")))
                                        :json-false t)))
                  blocks))))))
  (princ (json-encode (vconcat (nreverse blocks)))))
(setq command-line-args-left nil)
