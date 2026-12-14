# Auto-exported by litlib from notebooks/litlib/runtime/typing_mixin.ipynb — do not edit by hand

"""Runtime argument binding and type-checking mixin (`_TypingMixin`) for inline `$` / `$!` annotations and `%return -> T`."""

from __future__ import annotations

from ..transform.parsers import parse_return_line
from ..transform.types import ParsedInputs

import ast
import inspect
import math
import typing
from typing import Any

class _TypingMixin:
    def _bind_arguments(
        self,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        *,
        existing_inputs: ParsedInputs | None,
        arg_names: tuple[str, ...],
        kw_literals: tuple[str, ...] = (),
        arg_types: tuple[str, ...] = (),
        kw_types: dict[str, str] | None = None,
        explicit_edit: bool = False,
        call_name: str = "",
    ) -> tuple[dict[str, Any], str, bool]:
        """Bind call arguments into `(inputs_dict, inputs_spec_str, sig_changed)` for inline unfolding."""
        kw_literal_set = set(kw_literals)
        kw_type_map = dict(kw_types or {})
        if existing_inputs is not None and existing_inputs.params:
            # Build a real Python signature so positional/keyword/default binding matches Python exactly
            sig_params: list[inspect.Parameter] = []
            for p in existing_inputs.params:
                default = inspect.Parameter.empty
                if p.default_expr is not None:
                    try:
                        default = eval(p.default_expr, {}, {})
                    except Exception:
                        default = None
                sig_params.append(
                    inspect.Parameter(p.name, inspect.Parameter.POSITIONAL_OR_KEYWORD, default=default)
                )
            sig = inspect.Signature(sig_params)
            try:
                bound = sig.bind(*args, **kwargs)
                bound.apply_defaults()
                if explicit_edit and (kw_literal_set or any(arg_types) or kw_type_map):
                    # On explicit `$!fn(...)`: adopt literal defaults for params without defaults, AND
                    # update parameter type annotations whenever inline `arg: Type` overrides are supplied.
                    upgraded: list[tuple[str, str | None, str | None]] = []
                    changed = False
                    for idx, p in enumerate(existing_inputs.params):
                        ann = p.annotation
                        dflt = p.default_expr
                        call_ann: str | None = None
                        if p.name in kw_type_map:
                            call_ann = kw_type_map[p.name]
                        elif idx < len(args) and idx < len(arg_types) and arg_types[idx]:
                            call_ann = arg_types[idx]
                        if call_ann and self._normalize_type_str(call_ann) != self._normalize_type_str(ann):
                            ann = call_ann
                            changed = True
                        if dflt is None and p.name in kw_literal_set and p.name in kwargs:
                            inferred = self._infer_literal_default(kwargs[p.name])
                            if inferred is not None:
                                dflt = inferred
                                changed = True
                        upgraded.append((p.name, ann, dflt))
                    if changed:
                        new_spec = self._format_valid_signature(upgraded)
                        if new_spec != existing_inputs.raw_spec:
                            return dict(bound.arguments), new_spec, True
                return dict(bound.arguments), existing_inputs.raw_spec, False
            except TypeError:
                # Call signature changed (e.g. `$!step2()` with 0 args when `step2` had `# inputs: a`):
                # rebuild inputs from the new call args while preserving annotations for matching param names.
                existing_by_name = {p.name: p for p in existing_inputs.params}
                out: dict[str, Any] = {}
                pos_ann_by_name: dict[str, str] = {}
                used: set[str] = set()
                for idx, val in enumerate(args):
                    if idx < len(arg_names) and arg_names[idx]:
                        cand = arg_names[idx]
                    elif idx < len(existing_inputs.params):
                        cand = existing_inputs.params[idx].name
                    else:
                        label = f"${call_name}: " if call_name else ""
                        raise ValueError(
                            f"{label}positional argument #{idx + 1} ({val!r}) has no parameter name — "
                            "arguments must be named (pass a variable or keyword argument like `name=value`) "
                            "when creating or adding parameters."
                        ) from None
                    nm = cand
                    suffix = 1
                    while nm in used:
                        nm = f"{cand}_{suffix}"
                        suffix += 1
                    used.add(nm)
                    out[nm] = val
                    if idx < len(arg_types) and arg_types[idx]:
                        pos_ann_by_name[nm] = arg_types[idx]
                out.update(kwargs)
                # Build `(name, annotation, default_expr)` preserving annotations & trailing defaults safely
                param_items: list[tuple[str, str | None, str | None]] = []
                for k in out.keys():
                    override_ann = kw_type_map.get(k) or pos_ann_by_name.get(k)
                    if k in existing_by_name:
                        ep = existing_by_name[k]
                        param_items.append((k, override_ann or ep.annotation, ep.default_expr))
                    elif k in kwargs:
                        dflt = self._infer_literal_default(kwargs[k]) if k in kw_literal_set else None
                        param_items.append((k, override_ann, dflt))
                    else:
                        param_items.append((k, override_ann, None))
                return out, self._format_valid_signature(param_items), True

        bound_map: dict[str, Any] = {}
        used_new: set[str] = set()
        pos_items: list[tuple[str, str | None, str | None]] = []
        for idx, val in enumerate(args):
            if idx < len(arg_names) and arg_names[idx]:
                cand = arg_names[idx]
            else:
                label = f"${call_name}: " if call_name else ""
                raise ValueError(
                    f"{label}positional argument #{idx + 1} ({val!r}) has no parameter name — "
                    "arguments must be named (pass a variable or keyword argument like `name=value`) "
                    "when creating or adding parameters."
                )
            nm = cand
            suffix = 1
            while nm in used_new:
                nm = f"{cand}_{suffix}"
                suffix += 1
            used_new.add(nm)
            bound_map[nm] = val
            ann = arg_types[idx] if idx < len(arg_types) and arg_types[idx] else None
            pos_items.append((nm, ann, None))
        kw_items: list[tuple[str, str | None, str | None]] = []
        for k, v in kwargs.items():
            bound_map[k] = v
            dflt = self._infer_literal_default(v) if k in kw_literal_set else None
            kw_items.append((k, kw_type_map.get(k), dflt))
        # If an existing notebook had 0 inputs (`# inputs:`) and is now called with args, mark sig_changed!
        sig_changed = bool(bound_map) and (existing_inputs is not None)
        spec_str = self._format_valid_signature(pos_items + kw_items)
        return bound_map, spec_str, sig_changed

    @staticmethod
    def _infer_literal_default(val: Any) -> str | None:
        """Infer a clean Python literal default for scalar keyword arguments (e.g. `factor=2`, `sep=','`)."""
        if val is None or isinstance(val, (bool, int)):
            return repr(val)
        if isinstance(val, float) and math.isfinite(val):
            return repr(val)
        if isinstance(val, str) and len(val) <= 40 and "\n" not in val and "\r" not in val:
            return repr(val)
        return None

    @staticmethod
    def _format_valid_signature(items: list[tuple[str, str | None, str | None]]) -> str:
        """Format `(name, annotation, default_expr)` list, dropping non-trailing defaults so Python syntax stays valid."""
        seen_required = False
        cleaned_rev: list[tuple[str, str | None, str | None]] = []
        for nm, ann, dflt in reversed(items):
            if dflt is None:
                seen_required = True
                cleaned_rev.append((nm, ann, None))
            elif seen_required:
                cleaned_rev.append((nm, ann, None))
            else:
                cleaned_rev.append((nm, ann, dflt))
        parts: list[str] = []
        for nm, ann, dflt in reversed(cleaned_rev):
            s = f"{nm}: {ann}" if ann else nm
            if dflt is not None:
                s = f"{s} = {dflt}" if ann else f"{s}={dflt}"
            parts.append(s)
        return ", ".join(parts)

    @staticmethod
    def _matches_annotation(val: Any, ann: Any) -> bool:
        """Best-effort runtime check for concrete/generic/union annotations (never falsely rejects unknown types)."""
        if ann is inspect.Parameter.empty or ann is Any or ann is object:
            return True
        if ann is None:
            return val is None
        origin = typing.get_origin(ann)
        if origin is typing.Union or str(type(ann)) == "<class 'types.UnionType'>":
            return any(_TypingMixin._matches_annotation(val, a) for a in typing.get_args(ann))
        if origin is tuple:
            if not isinstance(val, tuple):
                return False
            t_args = typing.get_args(ann)
            if not t_args:
                return True
            if len(t_args) == 1 and t_args[0] == ():
                return len(val) == 0
            if len(t_args) == 2 and t_args[1] is Ellipsis:
                return True
            return len(val) == len(t_args) and all(
                _TypingMixin._matches_annotation(v, a) for v, a in zip(val, t_args, strict=True)
            )
        if origin is not None:
            return isinstance(val, origin) if isinstance(origin, type) else True
        if ann is float:
            return isinstance(val, (int, float)) and not isinstance(val, bool)
        if ann is int:
            return isinstance(val, int) and not isinstance(val, bool)
        if isinstance(ann, type):
            return isinstance(val, ann)
        return True

    @staticmethod
    def _is_valid_type_annotation(ann: Any) -> bool:
        """Return True if `ann` is a real Python type / typing construct (rejecting typos or non-type values like `123`)."""
        if ann is None or ann is Any or isinstance(ann, type):
            return True
        if typing.get_origin(ann) is not None or str(type(ann)) == "<class 'types.UnionType'>":
            return True
        return hasattr(ann, "__origin__") or isinstance(ann, typing.TypeVar)

    @classmethod
    def _validate_return_type(
        cls,
        call_name: str,
        value: Any,
        return_type: str | None,
        namespace: dict[str, Any] | None = None,
        *,
        strict: bool = False,
    ) -> None:
        """Validate a returned value against a `-> T` annotation.

        When `strict=True` (inside `%return`), unknown/invalid annotations like `-> flo` raise `TypeError`
        and keep the frame open; when `strict=False` (compiled call), unresolved local imports fail open.
        """
        if not return_type or not return_type.strip():
            return
        eval_ns: dict[str, Any] = {"Any": Any}
        if namespace:
            eval_ns.update(namespace)
        try:
            resolved = eval(return_type, eval_ns)
        except Exception as exc:
            if strict:
                raise TypeError(
                    f"${call_name}: invalid return type '{return_type}' ({type(exc).__name__}: {exc})"
                ) from None
            return
        if strict and not cls._is_valid_type_annotation(resolved):
            raise TypeError(
                f"${call_name}: '{return_type}' is not a valid type annotation (got {type(resolved).__name__})"
            )
        if not cls._matches_annotation(value, resolved):
            raise TypeError(
                f"${call_name}: return value expected {return_type}, "
                f"got {type(value).__name__} ({value!r})"
            )

    @classmethod
    def _validate_input_annotations(
        cls,
        call_name: str,
        parsed_inputs: ParsedInputs,
        inputs_bound: dict[str, Any],
        namespace: dict[str, Any] | None = None,
    ) -> None:
        """Strictly validate `# inputs:` annotations on `%return` (catches typos like `flo` AND live input mismatches)."""
        if not parsed_inputs.params:
            return
        eval_ns: dict[str, Any] = {"Any": Any}
        if namespace:
            eval_ns.update(namespace)
        for p in parsed_inputs.params:
            if not p.annotation or not p.annotation.strip():
                continue
            ann_str = p.annotation.strip()
            try:
                resolved = eval(ann_str, eval_ns)
            except Exception as exc:
                raise TypeError(
                    f"${call_name}: invalid input type '{ann_str}' for '{p.name}' ({type(exc).__name__}: {exc})"
                ) from None
            if not cls._is_valid_type_annotation(resolved):
                raise TypeError(
                    f"${call_name}: '{ann_str}' for '{p.name}' is not a valid type annotation (got {type(resolved).__name__})"
                )
            if p.name in inputs_bound:
                val = inputs_bound[p.name]
                if not cls._matches_annotation(val, resolved):
                    raise TypeError(
                        f"${call_name}: input '{p.name}' is {type(val).__name__} ({val!r}), "
                        f"which doesn't match annotation '{ann_str}' — update `# inputs:` to change or widen its type."
                    )

    @classmethod
    def _detect_input_mismatches(
        cls,
        parsed_inputs: ParsedInputs,
        inputs_bound: dict[str, Any],
        namespace: dict[str, Any] | None = None,
    ) -> list[str]:
        """Non-raising helper to surface input-type mismatches in the `$!` unfold header."""
        eval_ns: dict[str, Any] = {"Any": Any}
        if namespace:
            eval_ns.update(namespace)
        mismatches: list[str] = []
        for p in parsed_inputs.params:
            if not p.annotation or p.name not in inputs_bound:
                continue
            try:
                resolved = eval(p.annotation.strip(), eval_ns)
            except Exception:
                continue
            val = inputs_bound[p.name]
            if not cls._matches_annotation(val, resolved):
                mismatches.append(f"`{p.name}` (got `{type(val).__name__}`, annotated `{p.annotation.strip()}`)")
        return mismatches

    @staticmethod
    def _normalize_type_str(ann: str | None) -> str:
        """Canonicalize a type annotation string (e.g. `float|str` == `float | str`) for comparison."""
        if not ann or not ann.strip():
            return ""
        s = ann.strip()
        try:
            return ast.unparse(ast.parse(s, mode="eval"))
        except SyntaxError:
            return s

    @classmethod
    def _validate_call_site_annotations(
        cls,
        call_name: str,
        compiled_inputs: ParsedInputs,
        compiled_return_type: str | None,
        args: tuple[Any, ...],
        arg_types: tuple[str, ...],
        kw_types: dict[str, str],
        call_return_type: str | None = None,
    ) -> None:
        """On normal `$fn(x: T) -> R` calls, assert call-site annotations match the existing function's signature."""
        if not (any(arg_types) or kw_types or call_return_type):
            return
        by_name = {p.name: p for p in compiled_inputs.params}
        sig_str = compiled_inputs.signature_str()
        checks: list[tuple[str, str]] = []
        for idx, ann in enumerate(arg_types):
            if ann and idx < len(args) and idx < len(compiled_inputs.params):
                checks.append((compiled_inputs.params[idx].name, ann))
        for k, ann in kw_types.items():
            if ann and k in by_name:
                checks.append((k, ann))
        for pname, call_ann in checks:
            existing_ann = by_name[pname].annotation
            if cls._normalize_type_str(call_ann) != cls._normalize_type_str(existing_ann):
                existing_disp = f"'{pname}: {existing_ann}'" if existing_ann else f"untyped '{pname}'"
                raise TypeError(
                    f"${call_name}{sig_str}: call-site annotation '{pname}: {call_ann}' does not match existing {existing_disp}\n"
                    f"Tip: run `$!{call_name}(...)` to update its input types inline."
                )
        if call_return_type and cls._normalize_type_str(call_return_type) != cls._normalize_type_str(compiled_return_type):
            existing_disp = f"'-> {compiled_return_type}'" if compiled_return_type else "untyped return"
            raise TypeError(
                f"${call_name}{sig_str}: call-site return annotation '-> {call_return_type}' "
                f"does not match existing {existing_disp}\n"
                f"Tip: run `$!{call_name}(...) -> {call_return_type}` to update its return type inline."
            )

    @classmethod
    def _validate_type_expr(
        cls,
        call_name: str,
        ann_str: str,
        label: str,
        namespace: dict[str, Any] | None = None,
    ) -> None:
        """Strictly validate that `ann_str` resolves to a real Python type annotation (catches typos like `flo`)."""
        eval_ns: dict[str, Any] = {"Any": Any}
        if namespace:
            eval_ns.update(namespace)
        try:
            resolved = eval(ann_str.strip(), eval_ns)
        except Exception as exc:
            raise TypeError(
                f"${call_name}: invalid {label} type '{ann_str.strip()}' ({type(exc).__name__}: {exc})"
            ) from None
        if not cls._is_valid_type_annotation(resolved):
            raise TypeError(
                f"${call_name}: '{ann_str.strip()}' is not a valid {label} type annotation (got {type(resolved).__name__})"
            )

    @staticmethod
    def _rewrite_return_cell_type(content: str, new_return_type: str) -> str:
        """Update the trailing `-> ReturnType` on the last `%return` line inside a code cell."""
        lines = content.splitlines()
        for idx in range(len(lines) - 1, -1, -1):
            pr = parse_return_line(lines[idx])
            if pr is not None:
                flag = f" --{pr.on_return}" if pr.on_return else ""
                lines[idx] = f"%return{flag} {pr.expr} -> {new_return_type}"
                return "\n".join(lines)
        return content

    @classmethod
    def _validate_call_args(
        cls,
        call_name: str,
        entry_fn: Any,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> None:
        """Validate argument count/names and resolvable type annotations BEFORE running the notebook body.

        Raises a clean `TypeError` (with `$!` edit hint) instead of unfolding on call-site mistakes.
        """
        raw_sig = inspect.signature(entry_fn)
        user_params = [p for nm, p in raw_sig.parameters.items() if nm != "__litlib__"]
        user_sig = raw_sig.replace(parameters=user_params)
        try:
            bound = user_sig.bind(*args, **kwargs)
        except TypeError as exc:
            raise TypeError(
                f"${call_name}{user_sig}: {exc}\n"
                f"Tip: run `$!{call_name}(...)` to edit its inputs/signature inline."
            ) from None

        bound.apply_defaults()
        try:
            hints = typing.get_type_hints(entry_fn)
        except Exception:
            hints = {}
        for pname, pval in bound.arguments.items():
            ann = hints.get(pname, inspect.Parameter.empty)
            if ann is inspect.Parameter.empty:
                continue
            if not cls._matches_annotation(pval, ann):
                ann_str = getattr(ann, "__name__", str(ann))
                raise TypeError(
                    f"${call_name}{user_sig}: argument '{pname}' expected {ann_str}, "
                    f"got {type(pval).__name__} ({pval!r})\n"
                    f"Tip: run `$!{call_name}(...)` to edit its inputs/types inline."
                )

__all__ = ['_TypingMixin']
