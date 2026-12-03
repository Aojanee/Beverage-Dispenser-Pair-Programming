"""自动饮料机 GUI（第一部分）。Python 3.10+，仅依赖标准库 Tkinter。"""
from __future__ import annotations

import json
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

if __package__:
    from .backend import Backend, DemoBackend, OrderView
else:
    from backend import Backend, DemoBackend, OrderView

STATE_FILE = APP_DIR / "current_order.json"

STATUS_TEXT = {
    "pending_payment": "待支付",
    "payment_pending": "支付处理中",
    "processing": "处理中",
    "unpaid": "未支付",
    "paid": "已支付",
    "failed": "支付失败",
    "refunded": "已退款",
    "preparing": "制作中",
    "making": "制作中",
    "completed": "制作完成",
    "cancel_pending": "取消处理中",
    "cancelled": "已取消",
    "refund_pending": "退款中",
    "inventory_exception": "库存异常，待处理",
    "payment_failed": "支付失败",
}
PRODUCTION_TEXT = {
    "not_started": "尚未开始",
    "unknown": "制作结果待确认",
    "success": "制作成功",
    "failed_no_consumption": "制作失败（未消耗食材）",
    "partial_consumption": "部分制作，待核对",
}


class BeverageGUI:
    def __init__(self, root: tk.Tk, backend: Backend, backend_label: str = "整合后端") -> None:
        self.root = root
        self.backend = backend
        self.backend_label = backend_label
        self.ingredients = list(backend.list_ingredients())
        self.cart: dict[str, int] = {}
        self.current_order: OrderView | None = None
        self.unresolved_saved_order = False
        self._build_window()
        self._render_ingredients()
        self._restore_order()
        self._refresh_cart()
        self._update_controls()

    def _build_window(self) -> None:
        self.root.title("自动饮料机 — 顾客自助点单")
        self.root.geometry("1000x680")
        self.root.minsize(850, 580)
        self.root.configure(bg="#f3f6fa")

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Treeview", rowheight=30, font=("Microsoft YaHei UI", 10))
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("TButton", font=("Microsoft YaHei UI", 10), padding=(10, 6))
        style.configure("Primary.TButton", font=("Microsoft YaHei UI", 10, "bold"), padding=(12, 7))

        header = tk.Frame(self.root, bg="#18324b", height=86)
        header.pack(fill="x")
        header.pack_propagate(False)
        tk.Label(header, text="自动饮料机", fg="white", bg="#18324b",
                 font=("Microsoft YaHei UI", 22, "bold")).pack(anchor="w", padx=24, pady=(14, 0))
        tk.Label(header, text="选择食材 · 确认订单 · 完成支付", fg="#d8e4ef", bg="#18324b",
                 font=("Microsoft YaHei UI", 10)).pack(anchor="w", padx=26, pady=(2, 0))

        body = tk.Frame(self.root, bg="#f3f6fa")
        body.pack(fill="both", expand=True, padx=18, pady=16)
        left = tk.Frame(body, bg="white", highlightbackground="#dce4ec", highlightthickness=1)
        left.pack(side="left", fill="both", expand=True, padx=(0, 10))
        right = tk.Frame(body, bg="white", width=350, highlightbackground="#dce4ec", highlightthickness=1)
        right.pack(side="right", fill="y")
        right.pack_propagate(False)

        tk.Label(left, text="食材选择", bg="white", fg="#20364a",
                 font=("Microsoft YaHei UI", 15, "bold")).pack(anchor="w", padx=16, pady=(15, 4))
        tk.Label(left, text="选择食材并设置份数；价格以销售端创建订单时返回的金额为准。",
                 bg="white", fg="#657789", font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=16, pady=(0, 10))
        self.ingredient_tree = ttk.Treeview(left, columns=("name", "price", "stock", "status"), show="headings", height=12)
        for col, title, width in (("name", "食材名称", 150), ("price", "每份价格", 110), ("stock", "可用库存", 100), ("status", "状态", 100)):
            self.ingredient_tree.heading(col, text=title)
            self.ingredient_tree.column(col, width=width, anchor="center")
        self.ingredient_tree.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        controls = tk.Frame(left, bg="white")
        controls.pack(fill="x", padx=16, pady=(0, 16))
        ttk.Button(controls, text="添加 1 份", command=self._add_selected).pack(side="left")
        ttk.Button(controls, text="减少 1 份", command=self._remove_selected).pack(side="left", padx=8)
        ttk.Button(controls, text="刷新食材", command=self._reload_ingredients).pack(side="right")

        tk.Label(right, text="订单配置", bg="white", fg="#20364a",
                 font=("Microsoft YaHei UI", 15, "bold")).pack(anchor="w", padx=16, pady=(15, 8))
        tk.Label(right, text="饮料机编号", bg="white", fg="#526577",
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=16)
        self.machine_var = tk.StringVar(value="M01")
        ttk.Entry(right, textvariable=self.machine_var).pack(fill="x", padx=16, pady=(4, 10))
        self.cart_tree = ttk.Treeview(right, columns=("quantity", "subtotal"), show="tree headings", height=8)
        self.cart_tree.heading("#0", text="已选食材")
        self.cart_tree.heading("quantity", text="份数")
        self.cart_tree.heading("subtotal", text="小计")
        self.cart_tree.column("#0", width=130)
        self.cart_tree.column("quantity", width=55, anchor="center")
        self.cart_tree.column("subtotal", width=90, anchor="e")
        self.cart_tree.pack(fill="x", padx=16, pady=(0, 8))
        self.total_var = tk.StringVar(value="预估金额：¥0.00")
        tk.Label(right, textvariable=self.total_var, bg="white", fg="#18324b",
                 font=("Microsoft YaHei UI", 14, "bold")).pack(anchor="e", padx=16, pady=(0, 12))
        ttk.Separator(right).pack(fill="x", padx=16, pady=4)
        tk.Label(right, text="订单状态", bg="white", fg="#20364a",
                 font=("Microsoft YaHei UI", 12, "bold")).pack(anchor="w", padx=16, pady=(8, 4))
        self.order_id_var = tk.StringVar(value="尚未创建订单")
        tk.Label(right, textvariable=self.order_id_var, bg="white", fg="#657789",
                 font=("Microsoft YaHei UI", 8), wraplength=310, justify="left").pack(anchor="w", padx=16)
        self.status_var = tk.StringVar(value="请选择食材后创建订单。")
        tk.Label(right, textvariable=self.status_var, bg="white", fg="#245b80",
                 font=("Microsoft YaHei UI", 10, "bold"), wraplength=310, justify="left").pack(anchor="w", padx=16, pady=(8, 3))
        self.production_var = tk.StringVar(value="制作状态：尚未开始")
        tk.Label(right, textvariable=self.production_var, bg="white", fg="#657789",
                 font=("Microsoft YaHei UI", 9), wraplength=310, justify="left").pack(anchor="w", padx=16, pady=(0, 10))

        actions = tk.Frame(right, bg="white")
        actions.pack(fill="x", padx=16, pady=(0, 8))
        self.create_btn = ttk.Button(actions, text="创建订单", style="Primary.TButton", command=self._create_order)
        self.create_btn.pack(fill="x", pady=3)
        self.pay_btn = ttk.Button(actions, text="确认支付", command=self._pay)
        self.pay_btn.pack(fill="x", pady=3)
        self.cancel_btn = ttk.Button(actions, text="取消订单", command=self._cancel)
        self.cancel_btn.pack(fill="x", pady=3)
        self.refresh_btn = ttk.Button(actions, text="查询订单状态", command=self._refresh_status)
        self.refresh_btn.pack(fill="x", pady=3)
        self.new_btn = ttk.Button(actions, text="新订单 / 清空选择", command=self._new_order)
        self.new_btn.pack(fill="x", pady=3)

        footer = tk.Label(self.root, text=f"课程演示界面：当前使用{self.backend_label}；支付与设备为模拟实现，订单状态由后端返回。",
                          bg="#e8eef4", fg="#536879", font=("Microsoft YaHei UI", 9), anchor="w", padx=18, pady=7)
        footer.pack(fill="x", side="bottom")

    def _render_ingredients(self) -> None:
        for item in self.ingredient_tree.get_children():
            self.ingredient_tree.delete(item)
        for item in self.ingredients:
            stock = "未提供" if item.available_quantity is None else str(item.available_quantity)
            status = "可选" if item.enabled else "已停用"
            if item.available_quantity == 0:
                status = "缺货"
            self.ingredient_tree.insert("", "end", iid=item.ingredient_id,
                values=(item.name, self._money(item.unit_price), stock, status))

    def _reload_ingredients(self) -> None:
        try:
            self.ingredients = list(self.backend.list_ingredients())
            self._render_ingredients()
            self._refresh_cart()
        except Exception as exc:
            messagebox.showerror("刷新失败", str(exc))

    def _selected_ingredient(self):
        selection = self.ingredient_tree.selection()
        if not selection:
            messagebox.showinfo("提示", "请先在食材列表中选择一项。")
            return None
        ingredient_id = selection[0]
        return next((x for x in self.ingredients if x.ingredient_id == ingredient_id), None)

    def _add_selected(self) -> None:
        item = self._selected_ingredient()
        if item is None:
            return
        if not item.enabled or item.available_quantity == 0:
            messagebox.showwarning("暂不可选", f"{item.name}当前不可选。")
            return
        next_quantity = self.cart.get(item.ingredient_id, 0) + 1
        if item.available_quantity is not None and next_quantity > item.available_quantity:
            messagebox.showwarning("库存不足", f"{item.name}当前可用库存为 {item.available_quantity} 份。")
            return
        self.cart[item.ingredient_id] = next_quantity
        self._refresh_cart()

    def _remove_selected(self) -> None:
        item = self._selected_ingredient()
        if item is None or item.ingredient_id not in self.cart:
            return
        quantity = self.cart[item.ingredient_id] - 1
        if quantity <= 0:
            self.cart.pop(item.ingredient_id, None)
        else:
            self.cart[item.ingredient_id] = quantity
        self._refresh_cart()

    def _refresh_cart(self) -> None:
        for item in self.cart_tree.get_children():
            self.cart_tree.delete(item)
        catalog = {x.ingredient_id: x for x in self.ingredients}
        total = 0
        for ingredient_id, quantity in self.cart.items():
            item = catalog.get(ingredient_id)
            if item is None:
                continue
            subtotal = item.unit_price * quantity
            total += subtotal
            self.cart_tree.insert("", "end", text=item.name, values=(quantity, self._money(subtotal)))
        self.total_var.set(f"预估金额：{self._money(total)}")

    def _create_order(self) -> None:
        if self.unresolved_saved_order:
            messagebox.showwarning("旧订单待核实", "本地存在无法查询的旧订单记录。请先核实旧订单状态，再清除记录或继续下单。")
            return
        if self.current_order and self.current_order.order_status not in {"completed", "cancelled", "refunded", "payment_failed"}:
            messagebox.showwarning("订单处理中", "当前订单尚未结束，请先查询或处理当前订单。")
            return
        if not self.cart:
            messagebox.showinfo("提示", "请至少选择一种食材。")
            return
        machine_id = self.machine_var.get().strip()
        try:
            if not self.backend.machine_sellable(machine_id):
                raise ValueError("当前饮料机不可售，请检查设备状态。")
            order = self.backend.create_order(machine_id, dict(self.cart))
            self.current_order = order
            self._save_order()
            self._show_order(order)
            self._update_controls()
            messagebox.showinfo("订单已创建", f"订单创建成功。\n订单号：{order.order_id}\n应付金额：{self._money(order.payable_amount)}")
        except Exception as exc:
            messagebox.showerror("创建订单失败", str(exc))

    def _pay(self) -> None:
        if not self.current_order:
            return
        if not messagebox.askyesno("确认支付", f"确认提交 {self._money(self.current_order.payable_amount)} 的支付请求？\n支付结果以销售端返回为准。"):
            return
        try:
            order = self.backend.pay(self.current_order.order_id)
            self.current_order = order
            self._save_order()
            self._show_order(order)
            self._update_controls()
        except Exception as exc:
            messagebox.showerror("支付结果待确认", f"未能确认支付结果：{exc}\n请查询原订单，不要重复创建订单。")

    def _cancel(self) -> None:
        if not self.current_order:
            return
        if not messagebox.askyesno("取消订单", "确定取消当前订单吗？"):
            return
        try:
            order = self.backend.cancel_order(self.current_order.order_id)
            self.current_order = order
            self._save_order()
            self._show_order(order)
            self._update_controls()
        except Exception as exc:
            messagebox.showerror("取消结果待确认", f"未能确认取消结果：{exc}\n请查询原订单。")

    def _refresh_status(self) -> None:
        if not self.current_order:
            messagebox.showinfo("提示", "当前没有可查询的订单。")
            return
        try:
            order = self.backend.get_order_status(self.current_order.order_id)
            self.current_order = order
            self._save_order()
            self._show_order(order)
            self._update_controls()
        except Exception as exc:
            messagebox.showwarning("暂时无法查询", f"无法确认原订单状态：{exc}\n请勿直接重复下单。")

    def _new_order(self) -> None:
        if self.unresolved_saved_order:
            confirmed = messagebox.askyesno(
                "核实旧订单后清除",
                "当前后端无法查询上次订单。只有在你已通过订单记录/工作人员核实旧订单结果后，才可以清除本地记录。确认已经核实？",
            )
            if not confirmed:
                return
            self.unresolved_saved_order = False
        if self.current_order and self.current_order.order_status not in {"completed", "cancelled", "refunded", "payment_failed"}:
            messagebox.showwarning("订单处理中", "当前订单尚未结束，不能清空并创建新订单。")
            return
        self.cart.clear()
        self.current_order = None
        self.order_id_var.set("尚未创建订单")
        self.status_var.set("请选择食材后创建订单。")
        self.production_var.set("制作状态：尚未开始")
        self._delete_saved_order()
        self._refresh_cart()
        self._update_controls()

    def _show_order(self, order: OrderView) -> None:
        self.order_id_var.set(f"订单号：{order.order_id}")
        order_text = STATUS_TEXT.get(order.order_status, order.order_status)
        payment_text = STATUS_TEXT.get(order.payment_status, order.payment_status)
        self.status_var.set(f"订单：{order_text}  |  支付：{payment_text}\n应付金额：{self._money(order.payable_amount)}")
        production = PRODUCTION_TEXT.get(order.production_status, order.production_status)
        if order.payment_status == "refund_pending" or order.order_status == "refund_pending":
            production += "；退款处理中"
        elif order.payment_status == "refunded" or order.order_status == "refunded":
            production += "；已退款"
        self.production_var.set(f"制作状态：{production}" + (f"\n异常代码：{order.error_code}" if order.error_code else ""))

    def _update_controls(self) -> None:
        active = self.current_order is not None
        status = self.current_order.order_status if active else None
        terminal = status in {"completed", "cancelled", "refunded", "payment_failed"}
        self.create_btn.configure(state="disabled" if active and not terminal else "normal")
        self.pay_btn.configure(state="normal" if active and status == "pending_payment" else "disabled")
        self.cancel_btn.configure(state="normal" if active and status in {"pending_payment", "cancel_pending"} else "disabled")
        self.refresh_btn.configure(state="normal" if active else "disabled")
        self.new_btn.configure(state="normal" if (not active or terminal or self.unresolved_saved_order) else "disabled")
        if self.unresolved_saved_order:
            self.create_btn.configure(state="disabled")

    def _save_order(self) -> None:
        if not self.current_order:
            return
        data = {
            "order_id": self.current_order.order_id,
            "machine_id": self.current_order.machine_id,
            "cart": self.cart,
        }
        STATE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _restore_order(self) -> None:
        if not STATE_FILE.exists():
            return
        try:
            saved = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            self.cart = {str(k): int(v) for k, v in saved.get("cart", {}).items()}
            self.machine_var.set(saved.get("machine_id", "M01"))
            order = self.backend.get_order_status(saved["order_id"])
            self.current_order = order
            self._show_order(order)
        except Exception:
            # 保留文件并锁定新建订单，避免因后端状态未知而重复下单。
            self.unresolved_saved_order = True
            self.status_var.set("发现上次订单记录，但当前后端无法查询。请先核实原订单，不能直接重复下单。")
        self._refresh_cart()

    def _delete_saved_order(self) -> None:
        try:
            STATE_FILE.unlink(missing_ok=True)
        except OSError:
            pass

    @staticmethod
    def _money(cents: int) -> str:
        return f"¥{cents / 100:.2f}"


def _show_startup_error(error: Exception) -> None:
    detail = (
        f"无法启动整合后端：{error}\n\n"
        "请确认从项目根目录或 GUI 目录启动，并检查项目文件是否完整。"
    )
    try:
        dialog_root = tk.Tk()
        dialog_root.withdraw()
        messagebox.showerror("自动饮料机启动失败", detail, parent=dialog_root)
        dialog_root.destroy()
    except tk.TclError:
        print(detail, file=sys.stderr)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="自动饮料机 GUI")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="使用 GUI 内置的独立模拟后端，不连接整合业务模块",
    )
    parser.add_argument(
        "--demo-failure",
        action="store_true",
        help="使用独立模拟后端，并让下一笔订单进入制作失败/退款分支",
    )
    args = parser.parse_args()

    # 保留原 GUI 的独立演示方式；默认启动则连接团队整合后的业务模块。
    if args.demo or args.demo_failure:
        backend = DemoBackend()
        if args.demo_failure:
            backend.set_next_production_result("fail")
        root = tk.Tk()
        BeverageGUI(root, backend, backend_label="独立模拟后端")
        root.mainloop()
        return

    try:
        from beverage_backend.application import create_demo_application
        from beverage_backend.gui_backend import IntegratedGUIBackend

        application = create_demo_application()
    except Exception as exc:
        _show_startup_error(exc)
        raise SystemExit(1) from exc

    try:
        backend = IntegratedGUIBackend(application)
        root = tk.Tk()
        BeverageGUI(
            root,
            backend,
            backend_label="整合后端（模拟支付与设备）",
        )
        root.mainloop()
    finally:
        # 应用级临时数据库和食材副本必须一直存活到窗口关闭。
        application.close()


if __name__ == "__main__":
    main()
