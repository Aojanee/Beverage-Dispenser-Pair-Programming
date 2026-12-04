"""自动饮料机顾客自助点单 GUI。Python 3.10+，仅依赖标准库 Tkinter。

本文件仅负责 GUI 表现与交互，通过 GUI.backend.Backend 协议调用现有业务端。
不在 GUI 层直接修改库存、收款、制饮或业务数据库。
"""
from __future__ import annotations

import json
import random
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
else:  # python GUI/main.py
    from backend import Backend, DemoBackend, OrderView

STATE_FILE = APP_DIR / "current_order.json"

# A restrained oriental-tea palette: warm paper, ink green and muted brass.
C = {
    "paper": "#F4F0E7",
    "paper2": "#EAE3D5",
    "card": "#FBF9F4",
    "white": "#FFFDF8",
    "ink": "#1D332A",
    "green": "#244536",
    "green2": "#355B48",
    "green3": "#DDE7DE",
    "gold": "#B89A63",
    "gold2": "#D7C49A",
    "text": "#27382F",
    "muted": "#85877D",
    "line": "#DED8CB",
    "red": "#A44F43",
    "redbg": "#F3E5DF",
}

STATUS_TEXT = {
    "pending_payment": "待支付", "payment_pending": "支付处理中",
    "processing": "处理中", "unpaid": "未支付", "paid": "已支付",
    "failed": "支付失败", "refunded": "已退款", "preparing": "制作中",
    "making": "制作中", "completed": "制作完成", "cancel_pending": "取消处理中",
    "cancelled": "已取消", "refund_pending": "退款中",
    "inventory_exception": "库存异常，待处理", "payment_failed": "支付失败",
}
PRODUCTION_TEXT = {
    "not_started": "尚未开始", "unknown": "制作结果待确认", "success": "制作成功",
    "failed_no_consumption": "制作失败（未消耗食材）", "partial_consumption": "部分制作，待核对",
}

# Category metadata is presentation-only. The backend contract remains unchanged.
CATEGORY_BY_ID = {"I001": "base", "I002": "sweetener", "I003": "liquid", "I004": "dairy", "I005": "extra"}
CATEGORY_BY_NAME = {"咖啡液": "base", "茶底": "base", "糖浆": "sweetener",
                    "水": "liquid", "奶粉": "dairy", "牛奶": "dairy", "珍珠": "extra", "冰块": "extra"}
CATEGORY_META = {
    "base": ("饮品基底", "BASE", "#E8DDC6", "◉"),
    "sweetener": ("风味调节", "FLAVOUR", "#EFE4D0", "✦"),
    "liquid": ("液体配料", "LIQUID", "#DDE8E2", "≈"),
    "dairy": ("乳香配料", "CREAM", "#EEE5D8", "○"),
    "extra": ("口感配料", "TEXTURE", "#E2E9E5", "❄"),
    "other": ("精选配料", "INGREDIENT", "#E8E3D8", "✧"),
}


class BeverageGUI:
    """Premium self-service ordering screen using the existing Backend interface."""

    def __init__(self, root: tk.Tk, backend: Backend, backend_label: str = "整合后端") -> None:
        self.root = root
        self.backend = backend
        self.backend_label = backend_label
        self.ingredients = list(backend.list_ingredients())
        self.cart: dict[str, int] = {}
        self.current_order: OrderView | None = None
        self.unresolved_saved_order = False
        self._hero_canvas: tk.Canvas | None = None
        self._hero_photo: tk.PhotoImage | None = None
        self._ingredient_photos: dict[str, tk.PhotoImage] = {}
        self._hero_particles: list[dict] = []
        self._animation_job = None
        self._progress_canvas: tk.Canvas | None = None
        self._load_visual_assets()
        self._build_window()
        self._render_ingredients()
        self._restore_order()
        self._refresh_cart()
        self._update_controls()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Configure>", self._on_resize)
        self._animation_job = self.root.after(100, self._animate_hero)

    # ---------------------------------------------------------------- visual assets
    def _load_visual_assets(self) -> None:
        """Load local PNG assets through Tk; no Pillow or network is needed at runtime."""
        compact = self.root.winfo_screenwidth() < 1450
        hero_name = "hero_product_small.png" if compact else "hero_product.png"
        hero_path = APP_DIR / "assets" / hero_name
        if not hero_path.exists():
            hero_path = APP_DIR / "assets" / "tea_glass.png"
        try:
            self._hero_photo = tk.PhotoImage(file=str(hero_path))
        except tk.TclError:
            self._hero_photo = None

        suffix = "_small" if compact else ""
        image_files = {
            "base": f"ingredient_coffee{suffix}.png",
            "sweetener": f"ingredient_syrup{suffix}.png",
            "liquid": f"ingredient_water{suffix}.png",
            "dairy": f"ingredient_milk_powder{suffix}.png",
            "extra": f"ingredient_ice{suffix}.png",
            "other": f"ingredient_coffee{suffix}.png",
        }
        for category, filename in image_files.items():
            path = APP_DIR / "assets" / "ingredients" / filename
            if path.exists():
                try:
                    self._ingredient_photos[category] = tk.PhotoImage(file=str(path))
                except tk.TclError:
                    pass

    # ------------------------------------------------------------------ layout
    def _build_window(self) -> None:
        self.root.title("TEA LAB · 自动饮料机自助点单")
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        window_w = min(1440, max(1120, screen_w - 32))
        window_h = min(900, max(740, screen_h - 64))
        pos_x = max(0, (screen_w - window_w) // 2)
        pos_y = max(0, (screen_h - window_h) // 2)
        self.root.geometry(f"{window_w}x{window_h}+{pos_x}+{pos_y}")
        self.root.minsize(1120, 740)
        self.root.configure(bg=C["paper"])
        if sys.platform == "win32":
            try:
                self.root.state("zoomed")
            except tk.TclError:
                pass

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Tea.Treeview", background=C["card"], fieldbackground=C["card"],
                        foreground=C["text"], rowheight=30, borderwidth=0)

        # Brand navigation bar.
        nav = tk.Frame(self.root, bg=C["ink"], height=64)
        nav.pack(fill="x")
        nav.pack_propagate(False)
        brand = tk.Frame(nav, bg=C["ink"])
        brand.pack(side="left", padx=(34, 0), pady=11)
        tk.Label(brand, text="TEA  LAB", bg=C["ink"], fg=C["white"],
                 font=("Georgia", 20, "bold")).pack(anchor="w")
        tk.Label(brand, text="自动饮料机 · 顾客自助点单", bg=C["ink"], fg="#C9C7B8",
                 font=("Microsoft YaHei UI", 8)).pack(anchor="w", pady=(0, 0))

        nav_center = tk.Frame(nav, bg=C["ink"])
        nav_center.pack(side="left", expand=True, padx=30)
        for label in ("精选配料", "自由搭配", "订单结算"):
            tk.Label(nav_center, text=label, bg=C["ink"], fg="#D7D6CA",
                     font=("Microsoft YaHei UI", 10)).pack(side="left", padx=22)

        nav_right = tk.Frame(nav, bg=C["ink"])
        nav_right.pack(side="right", padx=34)
        tk.Label(nav_right, text="SELF-SERVICE  /  MACHINE", bg=C["ink"], fg="#AFAE9F",
                 font=("Arial", 7, "bold")).pack(anchor="e")
        self.machine_var = tk.StringVar(value="M01")
        machine_line = tk.Frame(nav_right, bg=C["ink"])
        machine_line.pack(anchor="e", pady=(3, 0))
        tk.Label(machine_line, text="设备编号", bg=C["ink"], fg="#C9C7B8",
                 font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(0, 7))
        self.machine_entry = tk.Entry(machine_line, textvariable=self.machine_var, width=8,
                                      relief="flat", bg="#30483B", fg=C["white"],
                                      insertbackground=C["white"], justify="center",
                                      font=("Arial", 10), bd=0)
        self.machine_entry.pack(side="left", ipady=4)

        # Editorial hero with a locally bundled tea product photograph.
        self._hero_canvas = tk.Canvas(self.root, height=220, bg=C["green"], highlightthickness=0)
        self._hero_canvas.pack(fill="x", padx=0, pady=0)
        self._draw_hero()

        # Main work area: ingredients on warm paper, order on deep green.
        body = tk.Frame(self.root, bg=C["paper"])
        body.pack(fill="both", expand=True, padx=22, pady=(13, 13))
        body.grid_columnconfigure(0, weight=7, uniform="content")
        body.grid_columnconfigure(1, weight=4, uniform="content")
        body.grid_rowconfigure(0, weight=1)

        self.left_panel = tk.Frame(body, bg=C["paper"])
        self.left_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 17))
        self.right_panel = tk.Frame(body, bg=C["green"], highlightthickness=0, width=390)
        self.right_panel.grid(row=0, column=1, sticky="nsew")
        self.right_panel.grid_propagate(False)

        self._build_ingredient_panel()
        self._build_order_panel()

        footer = tk.Frame(self.root, bg=C["paper2"], height=27)
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)
        tk.Label(footer,
                 text=f"{self.backend_label}  ·  加入购物车不扣库存，支付与制饮结果以业务端返回为准",
                 bg=C["paper2"], fg="#77786F", font=("Microsoft YaHei UI", 8),
                 anchor="w", padx=23).pack(fill="both", expand=True)

    def _draw_hero(self) -> None:
        canvas = self._hero_canvas
        if canvas is None:
            return
        canvas.delete("all")
        w = max(canvas.winfo_width(), 1120)
        h = 220
        canvas.create_rectangle(0, 0, w, h, fill=C["green"], outline="")
        # Low-contrast architectural lines.
        canvas.create_oval(w - 360, -185, w - 30, 145, outline="#41624F", width=1)
        canvas.create_oval(w - 310, -145, w - 75, 90, outline="#55715C", width=1)
        canvas.create_line(w - 440, 0, w - 440, h, fill="#365745", width=1)
        canvas.create_text(42, 35, anchor="w", text="A GOOD CUP BEGINS WITH GOOD INGREDIENTS",
                           fill=C["gold2"], font=("Arial", 8, "bold"))
        canvas.create_text(39, 88, anchor="w", text="一杯好饮，\n从一份好原料开始。",
                           fill=C["white"], font=("SimSun", 25, "bold"), justify="left")
        canvas.create_line(43, 169, 92, 169, fill=C["gold"], width=2)
        canvas.create_text(107, 169, anchor="w", text="甄选配料 · 自由搭配 · 即点即制",
                           fill="#D1D2C5", font=("Microsoft YaHei UI", 9))
        canvas.create_text(43, 198, anchor="w", text="CRAFTED FRESH  /  MADE FOR YOU",
                           fill="#9DAE9F", font=("Arial", 7, "bold"))
        cx = w - 245
        canvas.create_oval(cx - 190, -45, cx + 190, 255, outline="#41624F", width=1)
        canvas.create_oval(cx - 155, -18, cx + 155, 225, outline="#55715C", width=1)
        if self._hero_photo is not None:
            canvas.create_image(cx, 110, image=self._hero_photo, anchor="center")
        else:
            canvas.create_polygon(cx - 47, 48, cx + 47, 48, cx + 35, 143, cx - 35, 143,
                                  fill="#E7D9B8", outline="#E8D8B5", width=2)
            canvas.create_polygon(cx - 42, 76, cx + 42, 76, cx + 34, 139, cx - 34, 139,
                                  fill="#9C6E43", outline="")
            canvas.create_oval(cx - 43, 67, cx + 43, 83, fill="#D5B17A", outline="#EAD9B7", width=2)
        canvas.create_text(w - 74, 205, text="TEA  /  01", fill="#B8BBA9",
                           font=("Arial", 7, "bold"))
        self._hero_particles = []
        for _ in range(9):
            x = random.randint(int(w * 0.64), max(int(w - 35), int(w * 0.64) + 1))
            y = random.randint(10, h - 12)
            r = random.choice((2, 3, 4))
            dot = canvas.create_oval(x, y, x + r, y + r,
                                     fill=random.choice(("#9E9B70", "#C1A66F", "#71856C")), outline="")
            self._hero_particles.append({"id": dot, "x": x, "y": y, "r": r,
                                          "speed": random.uniform(0.25, 0.65),
                                          "drift": random.uniform(-0.16, 0.16)})

    def _build_ingredient_panel(self) -> None:
        title_row = tk.Frame(self.left_panel, bg=C["paper"])
        title_row.pack(fill="x", pady=(0, 9))
        title_block = tk.Frame(title_row, bg=C["paper"])
        title_block.pack(side="left")
        tk.Label(title_block, text="自由搭配", bg=C["paper"], fg=C["ink"],
                 font=("SimSun", 19, "bold")).pack(anchor="w")
        tk.Label(title_block, text="BUILD YOUR BLEND  /  01", bg=C["paper"], fg=C["gold"],
                 font=("Arial", 8, "bold")).pack(anchor="w", pady=(2, 0))
        self.ingredient_count_var = tk.StringVar(value="5 款精选配料")
        tk.Label(title_row, textvariable=self.ingredient_count_var, bg=C["paper"], fg=C["muted"],
                 font=("Microsoft YaHei UI", 8)).pack(side="right", pady=(14, 0))

        hint = tk.Frame(self.left_panel, bg="#EAE3D5", height=34)
        hint.pack(fill="x", pady=(0, 11))
        hint.pack_propagate(False)
        tk.Label(hint, text="✦   从饮品基底开始，逐步加入喜欢的风味与口感。每份价格以订单确认为准。",
                 bg="#EAE3D5", fg="#746B58", font=("Microsoft YaHei UI", 8),
                 anchor="w", padx=12).pack(fill="both", expand=True)

        self.cards_area = tk.Frame(self.left_panel, bg=C["paper"])
        self.cards_area.pack(fill="both", expand=True)
        for col in range(3):
            self.cards_area.grid_columnconfigure(col, weight=1, uniform="ingredient")
        for row in range(2):
            self.cards_area.grid_rowconfigure(row, weight=1, uniform="ingredient_row")

        bottom = tk.Frame(self.left_panel, bg=C["paper"])
        bottom.pack(fill="x", pady=(7, 0))
        tk.Label(bottom, text="INGREDIENTS  ·  FRESHLY PREPARED", bg=C["paper"], fg="#A09A8B",
                 font=("Arial", 7, "bold")).pack(side="left")
        self.refresh_link = tk.Label(bottom, text="↻  刷新食材", bg=C["paper"], fg=C["green2"],
                                     cursor="hand2", font=("Microsoft YaHei UI", 8, "bold"))
        self.refresh_link.pack(side="right")
        self.refresh_link.bind("<Button-1>", lambda _e: self._reload_ingredients())

    def _build_order_panel(self) -> None:
        head = tk.Frame(self.right_panel, bg=C["green"])
        head.pack(fill="x", padx=21, pady=(11, 7))
        tk.Label(head, text="本次搭配", bg=C["green"], fg=C["white"],
                 font=("SimSun", 18, "bold")).pack(side="left")
        tk.Label(head, text="YOUR BLEND", bg=C["green"], fg=C["gold2"],
                 font=("Arial", 8, "bold")).pack(side="right", pady=(8, 0))

        self.cart_summary = tk.Frame(self.right_panel, bg="#304F40", highlightthickness=1,
                                     highlightbackground="#496756")
        self.cart_summary.pack(fill="both", expand=False, padx=18)
        self.cart_rows = tk.Frame(self.cart_summary, bg="#304F40")
        self.cart_rows.pack(fill="both", expand=True, padx=13, pady=7)

        total_box = tk.Frame(self.right_panel, bg=C["green"])
        total_box.pack(fill="x", padx=21, pady=(8, 8))
        tk.Label(total_box, text="ESTIMATED TOTAL", bg=C["green"], fg="#C4CBBE",
                 font=("Arial", 7, "bold")).pack(anchor="w")
        self.total_var = tk.StringVar(value="¥0.00")
        tk.Label(total_box, textvariable=self.total_var, bg=C["green"], fg=C["gold2"],
                 font=("Georgia", 23, "bold")).pack(anchor="w", pady=(0, 0))
        tk.Label(total_box, text="订单金额以销售端创建订单时返回值为准",
                 bg=C["green"], fg="#AEBBAF", font=("Microsoft YaHei UI", 7)).pack(anchor="w")

        line = tk.Frame(self.right_panel, bg="#526E5D", height=1)
        line.pack(fill="x", padx=20, pady=(0, 7))
        progress_head = tk.Frame(self.right_panel, bg=C["green"])
        progress_head.pack(fill="x", padx=21)
        tk.Label(progress_head, text="订单进度", bg=C["green"], fg=C["white"],
                 font=("Microsoft YaHei UI", 10, "bold")).pack(side="left")
        tk.Label(progress_head, text="ORDER STATUS", bg=C["green"], fg="#B8C2B5",
                 font=("Arial", 7)).pack(side="right", pady=(3, 0))
        self._progress_canvas = tk.Canvas(self.right_panel, height=43, bg=C["green"], highlightthickness=0)
        self._progress_canvas.pack(fill="x", padx=15, pady=(0, 0))
        self._draw_progress(0)

        self.order_id_var = tk.StringVar(value="尚未创建订单")
        tk.Label(self.right_panel, textvariable=self.order_id_var, bg=C["green"], fg="#AEBBAF",
                 font=("Arial", 7), wraplength=345, justify="left").pack(anchor="w", padx=21, pady=(0, 3))
        self.status_var = tk.StringVar(value="选择配料后即可创建订单。")
        self.status_label = tk.Label(self.right_panel, textvariable=self.status_var,
                                     bg="#E5EBDD", fg=C["green"],
                                     font=("Microsoft YaHei UI", 8, "bold"),
                                     wraplength=340, justify="left", anchor="w",
                                     padx=10, pady=5)
        self.status_label.pack(fill="x", padx=18, pady=(0, 3))
        self.production_var = tk.StringVar(value="制作状态：尚未开始")
        tk.Label(self.right_panel, textvariable=self.production_var, bg=C["green"],
                 fg="#C4CBBE", font=("Microsoft YaHei UI", 8), wraplength=345,
                 justify="left").pack(anchor="w", padx=21, pady=(1, 4))

        actions = tk.Frame(self.right_panel, bg=C["green"])
        actions.pack(fill="x", padx=18, pady=(0, 8))
        self.create_btn = self._make_button(actions, "创建订单  →", self._create_order, primary=True)
        self.create_btn.pack(fill="x", pady=(0, 5), ipady=3)
        row1 = tk.Frame(actions, bg=C["green"])
        row1.pack(fill="x")
        self.pay_btn = self._make_button(row1, "确认支付", self._pay, secondary=True)
        self.pay_btn.pack(side="left", fill="x", expand=True, padx=(0, 4), ipady=1)
        self.cancel_btn = self._make_button(row1, "取消订单", self._cancel, secondary=True)
        self.cancel_btn.pack(side="left", fill="x", expand=True, padx=(4, 0), ipady=1)
        row2 = tk.Frame(actions, bg=C["green"])
        row2.pack(fill="x", pady=(5, 0))
        self.refresh_btn = self._make_button(row2, "查询状态", self._refresh_status, ghost=True)
        self.refresh_btn.pack(side="left", fill="x", expand=True, padx=(0, 4), ipady=1)
        self.new_btn = self._make_button(row2, "新订单", self._new_order, ghost=True)
        self.new_btn.pack(side="left", fill="x", expand=True, padx=(4, 0), ipady=1)

    # --------------------------------------------------------------- components
    def _make_button(self, parent, text, command, primary=False, secondary=False, ghost=False):
        if primary:
            bg, fg, hover = C["gold"], C["ink"], "#C8AD78"
        elif secondary:
            bg, fg, hover = "#E9E3D7", C["ink"], C["white"]
        elif ghost:
            bg, fg, hover = "#304F40", C["white"], "#3C604D"
        else:
            bg, fg, hover = C["paper2"], C["green"], C["white"]
        btn = tk.Button(parent, text=text, command=command, bg=bg, fg=fg,
                        activebackground=hover, activeforeground=fg, relief="flat", bd=0,
                        cursor="hand2", font=("Microsoft YaHei UI", 9, "bold" if primary else "normal"),
                        padx=9, pady=7, disabledforeground="#9A9B91")
        btn._normal_bg = bg
        btn._hover_bg = hover
        btn.bind("<Enter>", lambda _e, b=btn: b.configure(bg=b._hover_bg)
                 if str(b["state"]) == "normal" else None)
        btn.bind("<Leave>", lambda _e, b=btn: b.configure(bg=b._normal_bg)
                 if str(b["state"]) == "normal" else None)
        return btn

    def _render_ingredients(self) -> None:
        for child in self.cards_area.winfo_children():
            child.destroy()
        self._card_widgets = {}
        self.ingredient_count_var.set(f"{len(self.ingredients)} 款精选配料")
        for index, item in enumerate(self.ingredients):
            row, col = divmod(index, 3)
            category = self._category(item)
            category_cn, category_en, tint, symbol = CATEGORY_META[category]
            card = tk.Frame(self.cards_area, bg=C["card"], highlightbackground=C["line"],
                            highlightthickness=1, bd=0)
            card.grid(row=row, column=col, sticky="nsew", padx=(0 if col == 0 else 7, 7),
                      pady=(0, 10))
            self._card_widgets[item.ingredient_id] = card

            photo = self._ingredient_photos.get(category)
            if photo is not None:
                image_label = tk.Label(card, image=photo, bg=C["card"], bd=0, padx=0, pady=0)
                image_label.pack(fill="x", padx=0, pady=0)
            else:
                icon = tk.Canvas(card, width=54, height=54, bg=C["card"], highlightthickness=0)
                icon.pack(anchor="w", padx=12, pady=(9, 1))
                icon.create_oval(2, 2, 50, 50, fill=tint, outline="")
                self._draw_ingredient_icon(icon, symbol, category)

            info = tk.Frame(card, bg=C["card"])
            info.pack(fill="x", padx=14, pady=(5, 0))
            name_row = tk.Frame(info, bg=C["card"])
            name_row.pack(fill="x")
            tk.Label(name_row, text=item.name, bg=C["card"], fg=C["ink"],
                     font=("SimSun", 13, "bold")).pack(side="left")
            tk.Label(name_row, text=category_cn, bg="#F0E8D9", fg="#8A7755",
                     font=("Microsoft YaHei UI", 7), padx=7, pady=2).pack(side="right")
            tk.Label(info, text=f"¥{item.unit_price / 100:.2f}", bg=C["card"], fg=C["green"],
                     font=("Georgia", 18, "bold")).pack(anchor="w", pady=(2, 0))
            tk.Label(info, text=f"每份价格  /  {category_en}  ·  PER SERVING",
                     bg=C["card"], fg="#999487", font=("Arial", 7)).pack(anchor="w", pady=(0, 3))

            stock = "库存信息暂不可用" if item.available_quantity is None else f"可用库存  {item.available_quantity} 份"
            status = "可选" if item.enabled and item.available_quantity != 0 else (
                "缺货" if item.available_quantity == 0 else "暂不可选")
            state_color = C["green2"] if status == "可选" else C["red"]
            state_row = tk.Frame(card, bg=C["card"])
            state_row.pack(fill="x", padx=14, pady=(0, 5))
            tk.Label(state_row, text=stock, bg=C["card"], fg=C["muted"],
                     font=("Microsoft YaHei UI", 8)).pack(side="left")
            tk.Label(state_row, text=f"● {status}", bg=C["card"], fg=state_color,
                     font=("Microsoft YaHei UI", 8, "bold")).pack(side="right")

            selected = self.cart.get(item.ingredient_id, 0)
            action_row = tk.Frame(card, bg=C["card"])
            action_row.pack(fill="x", padx=12, pady=(0, 7))
            if selected:
                minus = self._make_button(
                    action_row, "−", lambda iid=item.ingredient_id: self._remove_by_id(iid),
                    secondary=True)
                minus.configure(width=4, padx=2, pady=2)
                minus.pack(side="left")
                tk.Label(action_row, text=f"{selected} 份", bg=C["card"], fg=C["ink"],
                         font=("Arial", 10, "bold"), width=7).pack(side="left", expand=True)
                plus = self._make_button(
                    action_row, "+", lambda iid=item.ingredient_id: self._add_by_id(iid),
                    primary=True)
                plus.configure(width=4, padx=2, pady=2)
                plus.pack(side="right")
            else:
                action = self._make_button(
                    action_row, "＋   加入搭配",
                    lambda iid=item.ingredient_id: self._add_by_id(iid),
                    primary=False)
                action.configure(pady=4)
                action.pack(fill="x", ipady=0)
            self._bind_card_hover(card)

    @staticmethod
    def _draw_ingredient_icon(canvas: tk.Canvas, symbol: str, category: str) -> None:
        color = C["green"]
        if category == "base":
            canvas.create_oval(11, 11, 29, 29, outline=color, width=2)
            canvas.create_arc(14, 14, 26, 26, start=20, extent=290, style="arc", outline=C["gold"], width=2)
        elif category == "sweetener":
            canvas.create_polygon(19, 8, 29, 19, 19, 30, 9, 19, fill=C["gold"], outline="")
        elif category == "liquid":
            canvas.create_line(19, 8, 10, 20, 10, 24, 13, 29, 19, 31, 25, 29, 28, 24, 28, 20,
                               smooth=True, fill=color, width=2)
        elif category == "dairy":
            canvas.create_oval(9, 11, 29, 29, outline=color, width=2)
            canvas.create_oval(15, 17, 23, 25, fill=C["gold"], outline="")
        else:
            canvas.create_line(19, 8, 19, 30, fill=color, width=2)
            canvas.create_line(8, 19, 30, 19, fill=color, width=2)
            canvas.create_line(11, 11, 27, 27, fill=color, width=2)
            canvas.create_line(27, 11, 11, 27, fill=color, width=2)

    def _bind_card_hover(self, card) -> None:
        def paint(color):
            card.configure(bg=color)
            for child in card.winfo_children():
                try:
                    child.configure(bg=color)
                except tk.TclError:
                    pass
                for sub in child.winfo_children():
                    try:
                        sub.configure(bg=color)
                    except tk.TclError:
                        pass
        card.bind("<Enter>", lambda _e: paint("#FFFDF9"))
        card.bind("<Leave>", lambda _e: paint(C["card"]))

    @staticmethod
    def _category(item) -> str:
        return CATEGORY_BY_ID.get(item.ingredient_id, CATEGORY_BY_NAME.get(item.name, "other"))

    # ------------------------------------------------------------- cart actions
    def _add_by_id(self, ingredient_id: str) -> None:
        item = next((x for x in self.ingredients if x.ingredient_id == ingredient_id), None)
        if item is None:
            return
        if not item.enabled or item.available_quantity == 0:
            self._set_notice(f"{item.name}当前不可选或已缺货。", error=True)
            return
        quantity = self.cart.get(ingredient_id, 0) + 1
        if item.available_quantity is not None and quantity > item.available_quantity:
            self._set_notice(f"{item.name}可用库存只有 {item.available_quantity} 份。", error=True)
            return
        self.cart[ingredient_id] = quantity
        self._render_ingredients()
        self._refresh_cart()
        self._set_notice(f"已加入 {item.name}。当前仅暂存搭配，尚未扣减库存。")

    def _remove_by_id(self, ingredient_id: str) -> None:
        if ingredient_id not in self.cart:
            return
        quantity = self.cart[ingredient_id] - 1
        if quantity <= 0:
            self.cart.pop(ingredient_id, None)
        else:
            self.cart[ingredient_id] = quantity
        self._render_ingredients()
        self._refresh_cart()

    def _refresh_cart(self) -> None:
        for child in self.cart_rows.winfo_children():
            child.destroy()
        catalog = {x.ingredient_id: x for x in self.ingredients}
        total = 0
        if not self.cart:
            empty = tk.Frame(self.cart_rows, bg="#304F40")
            empty.pack(fill="x", pady=(10, 12))
            tk.Label(empty, text="尚未选择配料", bg="#304F40", fg="#F2EFE4",
                     font=("SimSun", 11, "bold")).pack(anchor="center")
            tk.Label(empty, text="从左侧挑选喜欢的风味，开始定制本次饮品。",
                     bg="#304F40", fg="#B9C6B8", font=("Microsoft YaHei UI", 7),
                     justify="center").pack(anchor="center", pady=(3, 0))
        for ingredient_id, quantity in self.cart.items():
            item = catalog.get(ingredient_id)
            if item is None:
                continue
            subtotal = item.unit_price * quantity
            total += subtotal
            row = tk.Frame(self.cart_rows, bg="#304F40")
            row.pack(fill="x", pady=5)
            row.pack_configure(pady=2)
            tk.Label(row, text=item.name, bg="#304F40", fg=C["white"],
                     font=("Microsoft YaHei UI", 8, "bold"), width=7, anchor="w").pack(side="left")
            tk.Label(row, text=f"¥{item.unit_price / 100:.2f}", bg="#304F40", fg="#B7C2B5",
                     font=("Arial", 7), width=6, anchor="w").pack(side="left", padx=(2, 3))
            qty_area = tk.Frame(row, bg="#304F40")
            qty_area.pack(side="right")
            minus = self._make_button(qty_area, "−", lambda iid=ingredient_id: self._remove_by_id(iid), ghost=True)
            minus.configure(width=2, padx=1, pady=1)
            minus.pack(side="left")
            tk.Label(qty_area, text=str(quantity), bg="#304F40", fg=C["white"],
                     font=("Arial", 9, "bold"), width=2).pack(side="left")
            plus = self._make_button(qty_area, "+", lambda iid=ingredient_id: self._add_by_id(iid), ghost=True)
            plus.configure(width=2, padx=1, pady=1)
            plus.pack(side="left")
            tk.Label(row, text=f"¥{subtotal / 100:.2f}", bg="#304F40", fg=C["gold2"],
                     font=("Arial", 8, "bold"), width=7, anchor="e").pack(side="right", padx=(5, 2))
        self.total_var.set(f"¥{total / 100:.2f}")

    # ------------------------------------------------------------- order process
    def _validate_cart(self) -> str | None:
        """Use the existing ingredient service's validation when the integrated backend exposes it."""
        application = getattr(self.backend, "application", None)
        ingredients_service = getattr(application, "ingredients", None)
        validator = getattr(ingredients_service, "validate_recipe", None)
        if not callable(validator):
            return None
        result = validator(items=[{"ingredient_id": iid, "quantity": qty}
                                  for iid, qty in self.cart.items()])
        if result.get("valid"):
            return None
        errors = result.get("errors", [])
        messages = [item.get("message", "") for item in errors if item.get("message")]
        return "；".join(dict.fromkeys(messages)) or "当前配料组合不符合配方规则。"

    def _create_order(self) -> None:
        if self.unresolved_saved_order:
            self._set_notice("上次订单仍待核实，不能直接创建新订单。", error=True)
            return
        if self.current_order and self.current_order.order_status not in {
            "completed", "cancelled", "refunded", "payment_failed"
        }:
            self._set_notice("当前订单尚未结束，请先查询或处理原订单。", error=True)
            return
        if not self.cart:
            self._set_notice("请先选择至少一种食材。", error=True)
            return
        validation_message = self._validate_cart()
        if validation_message:
            self._set_notice(validation_message, error=True)
            return
        machine_id = self.machine_var.get().strip()
        try:
            if not self.backend.machine_sellable(machine_id):
                raise ValueError("当前饮料机不可售，请检查设备状态。")
            self.create_btn.configure(state="disabled", text="正在创建订单…")
            self.root.update_idletasks()
            order = self.backend.create_order(machine_id, dict(self.cart))
            self.current_order = order
            self._save_order()
            self._show_order(order)
            self._set_notice("订单已创建。请核对订单金额后确认支付。")
        except Exception as exc:
            self._set_notice(f"创建订单失败：{exc}", error=True)
        finally:
            self._update_controls()

    def _pay(self) -> None:
        if not self.current_order:
            return
        if not messagebox.askyesno("确认支付", f"确认提交 ¥{self.current_order.payable_amount / 100:.2f} 的支付请求？\n当前为课程演示支付。"):
            return
        try:
            self.pay_btn.configure(state="disabled", text="处理中…")
            self.root.update_idletasks()
            order = self.backend.pay(self.current_order.order_id)
            self.current_order = order
            self._save_order()
            self._show_order(order)
            self._reload_ingredients(show_error=False)
            self._set_notice("订单状态已更新，食材库存已重新读取。")
        except Exception as exc:
            self._set_notice(f"支付结果暂时无法确认：{exc}。请查询原订单，不要重复下单。", error=True)
        finally:
            self._update_controls()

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
            self._reload_ingredients(show_error=False)
            self._set_notice("取消结果已更新。")
        except Exception as exc:
            self._set_notice(f"取消结果暂时无法确认：{exc}", error=True)
        finally:
            self._update_controls()

    def _refresh_status(self) -> None:
        if not self.current_order:
            self._set_notice("当前没有可查询的订单。", error=True)
            return
        try:
            order = self.backend.get_order_status(self.current_order.order_id)
            self.current_order = order
            self._save_order()
            self._show_order(order)
            self._reload_ingredients(show_error=False)
            self._set_notice("已查询最新订单状态和库存。")
        except Exception as exc:
            self._set_notice(f"暂时无法查询原订单：{exc}。请勿重复下单。", error=True)
        finally:
            self._update_controls()

    def _new_order(self) -> None:
        if self.unresolved_saved_order:
            confirmed = messagebox.askyesno(
                "核实旧订单", "后端无法查询上次订单。请先确认旧订单已经结束，再清除本地记录。确认继续？"
            )
            if not confirmed:
                return
            self.unresolved_saved_order = False
        if self.current_order and self.current_order.order_status not in {
            "completed", "cancelled", "refunded", "payment_failed"
        }:
            self._set_notice("当前订单尚未结束，不能清空并创建新订单。", error=True)
            return
        self.cart.clear()
        self.current_order = None
        self.order_id_var.set("尚未创建订单")
        self.status_var.set("选择配料后即可创建订单。")
        self.production_var.set("制作状态：尚未开始")
        self._delete_saved_order()
        self._refresh_cart()
        self._draw_progress(0)
        self._set_notice("新订单已准备好。欢迎重新搭配。")
        self._update_controls()

    def _show_order(self, order: OrderView) -> None:
        self.order_id_var.set(f"订单编号  /  {order.order_id}")
        order_text = STATUS_TEXT.get(order.order_status, order.order_status)
        payment_text = STATUS_TEXT.get(order.payment_status, order.payment_status)
        self.status_var.set(f"订单：{order_text}   ·   支付：{payment_text}\n应付金额：¥{order.payable_amount / 100:.2f}")
        production = PRODUCTION_TEXT.get(order.production_status, order.production_status)
        if order.payment_status == "refund_pending" or order.order_status == "refund_pending":
            production += " · 退款处理中"
        elif order.payment_status == "refunded" or order.order_status == "refunded":
            production += " · 已退款"
        self.production_var.set(f"制作状态：{production}" + (f"\n异常代码：{order.error_code}" if order.error_code else ""))
        self._draw_progress(self._progress_step(order))

    @staticmethod
    def _progress_step(order: OrderView) -> int:
        if order.order_status in {"completed", "cancelled", "refunded", "payment_failed"}:
            return 4
        if order.payment_status in {"paid", "refund_pending", "refunded"} or order.production_status not in {"not_started", "unknown"}:
            return 3
        if order.order_status in {"payment_pending", "processing"}:
            return 2
        return 1

    def _draw_progress(self, step: int) -> None:
        canvas = self._progress_canvas
        if canvas is None:
            return
        canvas.delete("all")
        width = max(canvas.winfo_width(), 300)
        xs = [29, width * 0.36, width * 0.66, width - 29]
        labels = ["选择", "下单", "支付", "制饮"]
        y = 17
        canvas.create_line(xs[0], y, xs[-1], y, fill="#567060", width=2)
        if step > 0:
            canvas.create_line(xs[0], y, xs[min(step - 1, 3)], y, fill=C["gold"], width=2)
        for i, (x, label) in enumerate(zip(xs, labels), 1):
            fill = C["gold"] if i <= step else "#567060"
            canvas.create_oval(x - 5, y - 5, x + 5, y + 5, fill=fill, outline="")
            canvas.create_text(x, 39, text=label, fill="#E7E7DA" if i <= step else "#AEBBAF",
                               font=("Microsoft YaHei UI", 8))

    def _update_controls(self) -> None:
        active = self.current_order is not None
        status = self.current_order.order_status if active else None
        terminal = status in {"completed", "cancelled", "refunded", "payment_failed"}
        self._set_button(self.create_btn, not active or terminal)
        self._set_button(self.pay_btn, active and status == "pending_payment")
        self._set_button(self.cancel_btn, active and status in {"pending_payment", "cancel_pending"})
        self._set_button(self.refresh_btn, active)
        self._set_button(self.new_btn, (not active) or terminal or self.unresolved_saved_order)
        if self.unresolved_saved_order:
            self._set_button(self.create_btn, False)

    @staticmethod
    def _set_button(button, enabled: bool) -> None:
        if enabled:
            button.configure(state="normal", bg=button._normal_bg)
        else:
            button.configure(state="disabled", bg="#526A5B")

    # -------------------------------------------------------------- data/state
    def _reload_ingredients(self, show_error: bool = True) -> None:
        try:
            self.ingredients = list(self.backend.list_ingredients())
            self._render_ingredients()
            self._refresh_cart()
        except Exception as exc:
            if show_error:
                messagebox.showerror("刷新食材失败", str(exc))

    def _restore_order(self) -> None:
        if not STATE_FILE.exists():
            return
        try:
            saved = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            self.cart = {str(k): int(v) for k, v in saved.get("cart", {}).items()}
            self.machine_var.set(saved.get("machine_id", "M01"))
            self.current_order = self.backend.get_order_status(saved["order_id"])
            self._show_order(self.current_order)
        except Exception:
            # Backend order is in-memory in this course demo. Never silently replace an unknown order.
            self.unresolved_saved_order = True
            self.status_var.set("发现上次订单记录，但当前后端无法查询。请先核实原订单。")
        self._refresh_cart()

    def _save_order(self) -> None:
        if not self.current_order:
            return
        data = {"order_id": self.current_order.order_id,
                "machine_id": self.current_order.machine_id, "cart": self.cart}
        STATE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _delete_saved_order(self) -> None:
        try:
            STATE_FILE.unlink(missing_ok=True)
        except OSError:
            pass

    def _set_notice(self, message: str, error: bool = False) -> None:
        self.status_var.set(message)
        self.status_label.configure(bg=C["redbg"] if error else "#E5EBDD",
                                    fg=C["red"] if error else C["green"])

    def _animate_hero(self) -> None:
        if not self.root.winfo_exists() or self._hero_canvas is None:
            return
        width = max(self._hero_canvas.winfo_width(), 1120)
        for particle in self._hero_particles:
            particle["y"] -= particle["speed"]
            particle["x"] += particle["drift"]
            if particle["y"] < -5:
                particle["y"] = 222
                particle["x"] = random.randint(int(width * 0.64), max(int(width - 35), int(width * 0.64) + 1))
            x, y, r = particle["x"], particle["y"], particle["r"]
            self._hero_canvas.coords(particle["id"], x, y, x + r, y + r)
        self._animation_job = self.root.after(100, self._animate_hero)

    def _on_resize(self, event) -> None:
        if event.widget is self.root and self._hero_canvas is not None:
            self.root.after_idle(self._draw_hero)
            self.root.after_idle(lambda: self._draw_progress(self._progress_step(self.current_order)
                                                              if self.current_order else 0))

    def _on_close(self) -> None:
        if self._animation_job is not None:
            try:
                self.root.after_cancel(self._animation_job)
            except tk.TclError:
                pass
        self.root.destroy()

    @staticmethod
    def _money(cents: int) -> str:
        return f"¥{cents / 100:.2f}"


def _show_startup_error(error: Exception) -> None:
    detail = (f"无法启动整合后端：{error}\n\n请确认从项目根目录启动，并检查项目文件是否完整。")
    try:
        dialog_root = tk.Tk()
        dialog_root.withdraw()
        messagebox.showerror("自动饮料机启动失败", detail, parent=dialog_root)
        dialog_root.destroy()
    except tk.TclError:
        print(detail, file=sys.stderr)


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="自动饮料机顾客自助点单 GUI")
    parser.add_argument("--demo", action="store_true", help="使用 GUI 内置独立模拟后端")
    parser.add_argument("--demo-failure", action="store_true", help="模拟下一笔订单制饮失败")
    args = parser.parse_args()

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
        BeverageGUI(root, backend, backend_label="整合后端（模拟支付与设备）")
        root.mainloop()
    finally:
        application.close()


if __name__ == "__main__":
    main()
