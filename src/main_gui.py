# InverseEmPy1D
# Copyright 2026 Bashkeev Aiur Saianovich by Siberian School of Geoscience (iPolytech)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.


import os.path
import matplotlib
import numpy as np
from PySide6.QtGui import QActionGroup, QColor, QBrush, QFontMetrics, QIcon, QPixmap
from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QListWidget,
    QListWidgetItem, QMainWindow, QMenu, QMessageBox, QSizePolicy, QTableWidgetItem, QVBoxLayout, QWidget,
)
from matplotlib import ticker
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg, NavigationToolbar2QT as NavigationToolbar
from matplotlib.colors import LogNorm
from matplotlib.figure import Figure
from matplotlib.ticker import LogLocator
from mpl_toolkits.axes_grid1 import make_axes_locatable
from scipy.interpolate import griddata

from . import utils
from .gui import Ui_MainWindow
from .gui_dialogs import (
    AutoFittingSrcptsDialog, FiltersSelectionDialogs, InputDoubleDialog, InputIntegerDialog, ProfileSelectionDialog,
)
from .settings_dialog import CrossSectionSettingsDialog, MapSectionSettingsDialog

BLUE_COLOR = QColor(0, 255, 255)
YELLOW_COLOR = QColor(255, 255, 0)


class MplWidget(QWidget):

    def __init__(self, parent=None):
        QWidget.__init__(self, parent)
        self.ax = None
        matplotlib.rcParams.update({'font.size': 10})
        matplotlib.rcParams.update({'font.family': 'Times New Roman'})

        self.figure = Figure()
        self.figure.subplots_adjust(hspace=0.0)
        self.canvas = FigureCanvasQTAgg(self.figure)
        vertical_layout = QVBoxLayout()

        vertical_layout.addWidget(self.canvas)
        self.setLayout(vertical_layout)


class PseudoSectionWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._hidden_channels = set()  # Seconds, independent of display rounding and row order.
        self._lines = {}
        self._palette = matplotlib.colormaps['jet']
        self.plot = MplWidget(self)
        self.plot.figure.set_layout_engine('tight')
        self.plot.ax = self.plot.figure.add_subplot(111)
        layout = QHBoxLayout(self)
        chart = QVBoxLayout()
        self.toolbar = NavigationToolbar(self.plot.canvas, self)
        chart.addWidget(self.toolbar)
        chart.addWidget(self.plot)
        layout.addLayout(chart, 1)
        controls = QVBoxLayout()
        layout.addLayout(controls)
        switches = QHBoxLayout()
        self.observed = QCheckBox('Observed')
        self.theoretical = QCheckBox('Theoretical')
        for box in (self.observed, self.theoretical):
            box.setChecked(True)
            switches.addWidget(box)
            box.toggled.connect(self._update_visibility)
        controls.addLayout(switches)
        self.hide_unchecked = QCheckBox('Hide unchecked times')
        self.hide_unchecked.toggled.connect(self._update_channels)
        controls.addWidget(self.hide_unchecked)
        controls.addWidget(QLabel('Times, ms'))
        self.channels = QListWidget()
        self.channels.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.channels.setMinimumWidth(150)
        self.channels.setIconSize(QSize(20, 6))
        controls.addWidget(self.channels)
        self.channels.itemChanged.connect(self._channel_changed)
        self.channels.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.menu = QMenu(self.channels)
        self.menu.addAction('Check all', lambda: self._set_channel_checks(1))
        self.menu.addAction('Uncheck all', lambda: self._set_channel_checks(None))
        self.menu.addAction('Check every...', self._prompt_channel_step)
        self.channels.customContextMenuRequested.connect(
            lambda pos: self.menu.popup(self.channels.viewport().mapToGlobal(pos)))

    def reset_channel_visibility(self):
        self._hidden_channels.clear()

    def set_data(self, channels, distances, observed, theoretical, *, palette, log_y):
        ax = self.plot.ax
        ax.clear()
        self.toolbar.update()
        ax.set_xlabel('Distance, m')
        ax.set_ylabel('Emf/I, mV/A')
        if log_y:
            ax.set_yscale('log')
        else:
            ax.set_yscale('symlog', linthresh=0.015)
        ax.set_ymargin(0.05)
        ax.grid(True)
        self._palette = matplotlib.colormaps[palette]
        self._lines.clear()
        marker = 'o' if len(distances) == 1 else None
        with QSignalBlocker(self.channels):
            self.channels.clear()
            for i, value in enumerate(channels):
                key = float(value)
                item = QListWidgetItem(f'{key * 1000:.6g}')
                item.setData(Qt.ItemDataRole.UserRole, key)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                self.channels.addItem(item)
                obs = np.ma.masked_invalid(observed[i] * 1000)
                theory = np.ma.masked_invalid(theoretical[i] * 1000)
                if log_y:
                    obs = np.ma.masked_equal(np.abs(obs), 0)
                    theory = np.ma.masked_equal(np.abs(theory), 0)
                solid, = ax.plot(distances, obs, linestyle='-', marker=marker)
                dashed, = ax.plot(distances, theory, linestyle='--', marker=marker,
                                  markerfacecolor='none')
                self._lines[key] = (solid, dashed)
        if not len(channels):
            ax.text(0.5, 0.5, 'No time data for this profile', transform=ax.transAxes,
                    ha='center', va='center')
        length = float(distances[-1]) if len(distances) else 0.0
        margin = 0.05 * length if length > 0 else 0.5
        ax.set_xlim(-margin, length + margin)
        self._update_channels()

    def _channel_changed(self, item):
        key = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            self._hidden_channels.discard(key)
        else:
            self._hidden_channels.add(key)
        self._update_channels()

    def _prompt_channel_step(self):
        step, ok = QInputDialog.getInt(self, 'Check every...', 'Check every Nth channel',
                                       value=2, minValue=1, maxValue=99)
        if ok:
            self._set_channel_checks(step)

    def _set_channel_checks(self, step):
        keys = list(self._lines)
        self._hidden_channels.update(keys)
        if step is not None:
            self._hidden_channels.difference_update(keys[::step])
        self._update_channels()

    def _update_channels(self):
        count = sum(key not in self._hidden_channels for key in self._lines)
        colors = iter(self._palette.resampled(count)(np.arange(count))) if count else iter(())
        with QSignalBlocker(self.channels):
            for row in range(self.channels.count()):
                item = self.channels.item(row)
                key = item.data(Qt.ItemDataRole.UserRole)
                checked = key not in self._hidden_channels
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                item.setHidden(self.hide_unchecked.isChecked() and not checked)
                swatch = QPixmap(20, 5)
                if checked:
                    color = next(colors)
                    for line in self._lines[key]:
                        line.set_color(color)
                    swatch.fill(QColor.fromRgbF(*color))
                else:
                    swatch.fill(Qt.GlobalColor.transparent)
                item.setIcon(QIcon(swatch))
        self._update_visibility()

    def _update_visibility(self):
        for key, (solid, dashed) in self._lines.items():
            checked = key not in self._hidden_channels
            solid.set_visible(checked and self.observed.isChecked())
            dashed.set_visible(checked and self.theoretical.isChecked())
        ax = self.plot.ax
        ax.relim(visible_only=True)
        if np.isfinite(ax.dataLim.intervaly).all():
            ax.set_autoscaley_on(True)
            ax.autoscale_view(tight=True, scalex=False)
        elif ax.get_yscale() == 'log':
            ax.set_ylim(1e-3, 1)
        else:
            ax.set_ylim(-1, 1)
        self.plot.canvas.draw_idle()


class MainGui(QMainWindow, Ui_MainWindow):
    calculation_requested = Signal(str, list)
    profiles_requested = Signal(str, list)
    stop_requested = Signal()
    calculation_close_requested = Signal()
    calculation_tip = 'Left click for selected pickets. Right click for profiles.'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setupUi(self)
        self.menuOptions.addSeparator()
        menu = self.menuOptions.addMenu('Calculation mode')
        self.backend_group = QActionGroup(menu)
        self.backend_actions = {}
        for name, label in (('empymod', 'CPU Empymod'), ('native', 'CPU Native')):
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setData(name)
            self.backend_group.addAction(action)
            self.backend_actions[name] = action
        self.actionMaxProcesses = self.menuOptions.addAction('Max processes…')
        self._calculation_kind = None
        self._calculation_buttons = {
            'direct': self.btnDirectProblem,
            'inverse': self.btnInverseProblem,
        }
        for kind, button in self._calculation_buttons.items():
            button.setToolTip(self.calculation_tip)
            button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            button.clicked.connect(lambda checked=False, k=kind: self._request_calculation(k))
            button.customContextMenuRequested.connect(
                lambda pos, k=kind: self._request_profile_calculation(k))

        self.lblPath.setMaximumWidth(300)
        self.lblPath.setWordWrap(True)
        self.lblPath.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

        # Таблица пикетов
        table_pickets_header = ['Pk', 'Error, %', 'Status', 'Area, m2', 'Height, m', 'src_pts', 'begin', 'end']

        self.tablePickets.setColumnCount(len(table_pickets_header))
        self.tablePickets.setHorizontalHeaderLabels(table_pickets_header)
        #self.verticalLayout_2.parentWidget().width()

        self.tablePickets.setMaximumWidth(int(self.width() / 4))
        # ширина колонок
        metrics = QFontMetrics(self.tablePickets.font())
        self.tablePickets.setColumnWidth(0, metrics.horizontalAdvance('00000____'))
        self.tablePickets.setColumnWidth(1, metrics.horizontalAdvance('Error, %____'))
        self.tablePickets.setColumnWidth(2, metrics.horizontalAdvance('Status____'))
        self.tablePickets.setColumnWidth(3, metrics.horizontalAdvance('Area, m2__'))
        self.tablePickets.setColumnWidth(4, metrics.horizontalAdvance('Height, m__'))
        self.tablePickets.setColumnWidth(5, metrics.horizontalAdvance('src_pts__'))
        self.tablePickets.setColumnWidth(6, metrics.horizontalAdvance('begin__'))
        self.tablePickets.setColumnWidth(7, metrics.horizontalAdvance('end__'))
        # видимость
        self.tablePickets.setColumnHidden(3, not self.checkBoxTablePicketsAdvanceColumnView.isChecked())
        self.tablePickets.setColumnHidden(4, not self.checkBoxTablePicketsAdvanceColumnView.isChecked())
        self.tablePickets.setColumnHidden(5, not self.checkBoxTablePicketsAdvanceColumnView.isChecked())
        self.tablePickets.setColumnHidden(6, not self.checkBoxTablePicketsAdvanceColumnView.isChecked())
        self.tablePickets.setColumnHidden(7, not self.checkBoxTablePicketsAdvanceColumnView.isChecked())

        self.tablePickets.setRowCount(0)

        # Минимальная ширина спин боксов
        self.spinBoxBeginTime.setMinimumWidth(80)
        self.spinBoxEndTime.setMinimumWidth(80)

        # Таблица моделей
        self.tableModel.setColumnCount(3)
        self.tableModel.setHorizontalHeaderLabels(['ρ, Ohmm', 'h, m', 'z, m'])
        self.tableModel.setColumnWidth(0, 75)
        self.tableModel.setColumnWidth(1, 75)
        self.tableModel.setColumnWidth(2, 75)
        self.tableModel.setRowCount(0)

        # Таблица границ моделей
        self.tableModelBorders.setColumnCount(4)
        self.tableModelBorders.setHorizontalHeaderLabels(['ρ_min', 'ρ_max', 'h_min', 'h_max'])
        self.tableModelBorders.setColumnWidth(0, 75)
        self.tableModelBorders.setColumnWidth(1, 75)
        self.tableModelBorders.setColumnWidth(2, 75)
        self.tableModelBorders.setColumnWidth(3, 75)
        self.tableModelBorders.setRowCount(0)

        # Графика
        # Таб 1
        # разрез
        label_cross = QLabel()
        label_cross.setMaximumHeight(14)
        label_cross.setText('Cross-section')
        self.layoutGraphics.addWidget(label_cross)
        self.crossSectionPlot = MplWidget()
        self.crossSectionPlot.ax = self.crossSectionPlot.figure.add_subplot(111)
        self.crossSectionPlot.ax.set_xlabel('Pickets')
        self.crossSectionPlot.ax.set_ylabel('Depth, m')
        self.crossSectionPlot.figure.tight_layout()
        self.layoutGraphics.addWidget(NavigationToolbar(self.crossSectionPlot.canvas, self))
        self.layoutGraphics.addWidget(self.crossSectionPlot)
        self.layoutGraphics.setContentsMargins(0, 0, 0, 0)
        self.layoutGraphics.setSpacing(0)
        # диапазон значений для цвета
        self.cross_section_min_value_colorbar = 0
        self.cross_section_max_value_colorbar = 0
        self.cross_section_auto_value_color_bar = True
        self.cross_section_color_palette = 'jet'
        # диапазон шкалы z
        self.cross_section_min_value_altitude = 0
        self.cross_section_max_value_altitude = 0
        self.cross_section_auto_value_altitude = True
        # развернутый профиль
        self.cross_section_reversed = False
        # Отображение графика ошибок
        self.cross_section_error_view = True
        # Отображение надписей пикетов
        self.cross_section_pk_label_view = True

        # кривые
        label_curve = QLabel()
        label_curve.setMaximumHeight(14)
        label_curve.setText('Curves')
        self.layoutGraphics.addWidget(label_curve)
        self.check_box_curves_plot_log_y = QCheckBox()
        self.check_box_curves_plot_log_y.setText('Log Y')
        self.check_box_curves_plot_log_y.setChecked(True)
        self.layoutGraphics.addWidget(self.check_box_curves_plot_log_y)
        self.curvesPlot = MplWidget()
        self.curvesPlot.ax = self.curvesPlot.figure.add_subplot(111)
        self.curvesPlot.ax.set_xlabel('Times, ms')
        self.curvesPlot.ax.set_ylabel('Emf/I, mV/A')
        self.curvesPlot.figure.tight_layout()
        self.layoutGraphics.addWidget(NavigationToolbar(self.curvesPlot.canvas, self))
        self.layoutGraphics.addWidget(self.curvesPlot)
        self.curves_plot_log_y = self.check_box_curves_plot_log_y.isChecked()

        # Таб 2
        # карта
        self.mapPlot = MplWidget()
        self.mapPlot.ax = self.mapPlot.figure.add_subplot(111)
        self.mapPlot.ax.set_xlabel('X')
        self.mapPlot.ax.set_ylabel('Y')
        self.mapPlot.figure.tight_layout()
        self.layoutMapGraphics.addWidget(NavigationToolbar(self.mapPlot.canvas, self))
        self.layoutMapGraphics.addWidget(self.mapPlot)
        self.layoutMapGraphics.setContentsMargins(0, 0, 0, 0)
        self.layoutMapGraphics.setSpacing(0)
        self.map_section_is_relative_depths = True
        self.map_section_is_view_pickets_label = True
        self.map_section_excluding_profiles = []
        self.cube_data: np.ndarray | None = None
        self.verticalSliderMap.setTickInterval(1)

        # Таб 3
        # псевдосекция
        self.time_pseudo_section = PseudoSectionWidget(self.tabPseudoSection)
        self.layoutPseudoSection.addWidget(self.time_pseudo_section)

        self.tab_widget.setCurrentWidget(self.tab_widget.findChild(QWidget, 'tabProfile'))

        # MAX ITERATION
        self.spinBoxMaxIteration.setMinimum(1)
        self.spinBoxMaxIteration.setMaximum(500)

    def open_file_dialog(self, _title='Выберите файл', _filter='Все файлы (*)') -> str:
        file_path, _ = QFileDialog.getOpenFileName(self.centralwidget, _title, '', _filter)
        return file_path

    def save_file_dialog(self, _title='Выберите файл', _filter='Все файлы (*)') -> str:
        file_path, _ = QFileDialog.getSaveFileName(self.centralwidget, _title, '', _filter)
        return file_path

    def show_error(self, message):
        QMessageBox.critical(self.centralwidget, 'Ошибка', message)

    def show_information(self, message):
        QMessageBox.information(self.centralwidget, 'Information', message)

    def show_question_yes_no(self, title, question):
        ans = QMessageBox.question(self.centralwidget, title, question)
        if ans == QMessageBox.StandardButton.Yes:
            return True
        else:
            return False

    def show_select_profiles(self, profiles, title='Select profiles', all_checked=True):
        dialog = ProfileSelectionDialog(self.centralwidget, title, profiles, all_checked)
        result = dialog.exec()
        if result == QDialog.DialogCode.Accepted:
            return dialog.selected_profile
        return []

    def show_alpha_coefficient_input(self, default_value: float = 0.010):
        dialog = InputDoubleDialog(self.centralwidget, 'Input alpha coefficient', default_value)
        result = dialog.exec()
        if result == QDialog.DialogCode.Accepted:
            return dialog.double_value
        return None

    def show_auto_fitting_srcpts_input(self) -> tuple[int, float] | None:
        dialog = AutoFittingSrcptsDialog(self.centralwidget)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return dialog.reference_srcpts.value(), dialog.rmsre_threshold
        return None

    def show_srcpts_input(self, default_value: int = 7):
        dialog = InputIntegerDialog(self.centralwidget, 'Input scrpts', default_value)
        result = dialog.exec()
        if result == QDialog.DialogCode.Accepted:
            return dialog.integer_value
        return None

    def show_select_filters(self, h_filters, f_filters, selected_filters):
        dialog = FiltersSelectionDialogs(self.centralwidget, 'Select filters', h_filters, f_filters, selected_filters)
        result = dialog.exec()
        if result == QDialog.DialogCode.Accepted:
            self.lblHtArg.setText(f'Hankel: {dialog.selected_filters[0]}')
            self.lblFtArg.setText(f'Fourier: {dialog.selected_filters[1]}')
            return dialog.selected_filters
        return []

    def fill_vci_alpha_coefficient_menu(self, value):
        self.actionVCI_alpha.setText(f'VCI alpha = {value:.3f}')

    def fill_srcpts_menu(self, value):
        self.actionSrcpts.setText(f'srcpts: {value}')

    def fill_turn_off_menu(self, value):
        self.actionTurn_off_0_01_ms.setText(f'turn off: {value} ms')

    def fill_path_label(self, _path):
        self.lblPath.setText(os.path.basename(_path))

    def fill_combo_box_select_profile(self, profile_list):
        self.comboBoxSelectProfile.clear()
        self.comboBoxSelectProfile.addItems(profile_list)

    def fill_table_pickets(self, data: list) -> None:
        """
        Заполнение таблицы с пикетами
        :param data: лист из словарей
        :return:
        """
        self.tablePickets.clearContents()
        self.tablePickets.setRowCount(0)
        self.tablePickets.setRowCount(len(data))
        for i, res in enumerate(data):
            self.tablePickets.setItem(i, 0, QTableWidgetItem(f'{res['pk']:d}'))
            self.tablePickets.setItem(i, 1, QTableWidgetItem(f'{res['error']:.2f}'))
            self.tablePickets.setItem(i, 2, QTableWidgetItem('Ready'))
            self.tablePickets.setItem(i, 3, QTableWidgetItem(f'{res['area']:.2f}'))
            self.tablePickets.setItem(i, 4, QTableWidgetItem(f'{res['height']:.2f}'))
            self.tablePickets.setItem(i, 5, QTableWidgetItem(f'{res['src_pts']:d}'))
            self.tablePickets.setItem(i, 6, QTableWidgetItem(f'{res['begin_time']:d}'))
            self.tablePickets.setItem(i, 7, QTableWidgetItem(f'{res['end_time']:d}'))
        self.tablePickets.resizeColumnsToContents()

    def get_selected_profile(self):
        return self.comboBoxSelectProfile.currentText()

    def curves_plot(self, times, observed, theoretical, begin_time, end_time, err=0.0):
        if times is None or len(times) == 0:
            print('Нет времен')
            return

        times = times * 1000  # s -> ms

        self.curvesPlot.ax.clear()
        if self.curves_plot_log_y:
            # Логарифмический масштаб
            if observed is not None:
                t1, c1, t2, c2 = utils.separate_curve_pos_neg(times, observed)
                self.curvesPlot.ax.loglog(t1, c1 * 1000, 'b^', alpha=0.1)
                self.curvesPlot.ax.loglog(t2, abs(c2) * 1000, 'bv', alpha=0.1)
                if begin_time != end_time:
                    t1, c1, t2, c2 = utils.separate_curve_pos_neg(times[begin_time: end_time + 1],
                                                                  observed[begin_time: end_time + 1])
                    self.curvesPlot.ax.loglog(t1, c1 * 1000, 'b^', label='Obs (+)')
                    self.curvesPlot.ax.loglog(t2, abs(c2) * 1000, 'bv', label='Obs (-)')

            if theoretical is not None and len(theoretical) != 0:
                t1, c1, t2, c2 = utils.separate_curve_pos_neg(times, theoretical)
                self.curvesPlot.ax.loglog(t1, c1 * 1000, 'r^--', alpha=0.2)
                self.curvesPlot.ax.loglog(t2, abs(c2) * 1000, 'rv--', alpha=0.2)
                if begin_time != end_time:
                    t1, c1, t2, c2 = utils.separate_curve_pos_neg(times[begin_time: end_time + 1],
                                                                  theoretical[begin_time: end_time + 1])
                    self.curvesPlot.ax.loglog(t1, c1 * 1000, 'r^--', label='Theor (+)')
                    self.curvesPlot.ax.loglog(t2, abs(c2) * 1000, 'rv--', label='Theor (-)')
        else:
            # псевдологарифмический масштаб
            if observed is not None:
                self.curvesPlot.ax.plot(times, observed * 1000, 'bo', alpha=0.1)
                if begin_time != end_time:
                    self.curvesPlot.ax.plot(times, observed * 1000, 'bo', label='Obs')
            if theoretical is not None and len(theoretical) != 0:
                self.curvesPlot.ax.plot(times, theoretical * 1000, 'ro--', alpha=0.2, mfc='white')
                if begin_time != end_time:
                    self.curvesPlot.ax.plot(times, theoretical * 1000, 'ro--', label='Theor', mfc='white')
            self.curvesPlot.ax.set_xscale('log')
            self.curvesPlot.ax.set_yscale('symlog', linthresh=0.015)

        self.curvesPlot.ax.set_title(f'RMSRE is {err:.2f}%')
        self.curvesPlot.ax.grid()
        self.curvesPlot.ax.legend()
        self.curvesPlot.ax.set_xlabel('Times, ms')
        self.curvesPlot.ax.set_ylabel('Emf/I, mV/A')
        self.curvesPlot.figure.tight_layout()
        self.curvesPlot.canvas.draw_idle()

    def cross_section_plot(self, data_for_mesh, data_for_errors):
        """
        Отрисовка разреза
        :param data_for_mesh:
        :param data_for_errors:
        :return:
        """
        X, Z, rho_by_every_meter_2d = data_for_mesh
        distances, errors, pickets = data_for_errors
        errors = errors * 100

        for ax in self.crossSectionPlot.canvas.figure.axes:
            ax.set_xscale('linear')  # Чтобы не было warning non-linear
            ax.clear()
        self.crossSectionPlot.canvas.figure.clf()
        self.crossSectionPlot.ax = self.crossSectionPlot.figure.add_subplot(111)

        if self.cross_section_auto_value_color_bar:
            v_min = np.min(rho_by_every_meter_2d)
            v_max = np.max(rho_by_every_meter_2d)
        else:
            v_min = self.cross_section_min_value_colorbar
            v_max = self.cross_section_max_value_colorbar

        self.cross_section_min_value_colorbar, self.cross_section_max_value_colorbar = v_min, v_max

        cmap = matplotlib.colormaps[self.cross_section_color_palette]

        mesh = self.crossSectionPlot.ax.pcolormesh(X, Z, rho_by_every_meter_2d,
                                                   norm=LogNorm(v_min, v_max, True), shading='nearest', cmap=cmap)

        cbar = self.crossSectionPlot.figure.colorbar(mesh, ax=self.crossSectionPlot.ax,
                                                     ticks=LogLocator(subs=range(10)),
                                                     format=ticker.LogFormatterMathtext(labelOnlyBase=False),
                                                     label='Удельное сопротивление (Ом·м)',
                                                     fraction=0.03, pad=0.05, extend='both')

        self.crossSectionPlot.ax.set_xlabel('Distances, m')
        self.crossSectionPlot.ax.set_ylabel('Alt, m')

        if self.cross_section_auto_value_altitude:
            basement_z = Z[:, -1]

            min_lim = basement_z.max()
            max_lim = Z.max()
            max_lim = max_lim + max_lim * 0.02
        else:
            min_lim = self.cross_section_min_value_altitude
            max_lim = self.cross_section_max_value_altitude

        self.cross_section_min_value_altitude, self.cross_section_max_value_altitude = min_lim, max_lim
        self.crossSectionPlot.ax.set_ylim(min_lim, max_lim)
        self.crossSectionPlot.ax.grid()

        # график ошибок
        if self.cross_section_error_view:
            ax2 = self.crossSectionPlot.ax.twinx()
            ax2.plot(distances, errors, 'ko--', linewidth=0.7, markersize=1, label='Error, %')
            ax2.set_ylabel('Error, %', color='k')
            ax2.set_ylim(0.0, max(errors) + 1)
            ax2.tick_params(axis='y', labelcolor='k')
            ax2.grid(False)

        # График с пикетами
        relief = Z[:, 0].copy()
        self.crossSectionPlot.ax.plot(distances, relief, 'ko-', linewidth=0.7, markersize=1)
        # отображение надписей
        if self.cross_section_pk_label_view:
            for i, (x, y, label) in enumerate(zip(distances, relief, pickets)):
                self.crossSectionPlot.ax.annotate(f'{label}', xy=(x, y + y * 0.005),
                                                  ha='center', va='bottom', rotation='vertical', fontsize=8)

        self.crossSectionPlot.figure.tight_layout()
        self.crossSectionPlot.canvas.draw_idle()

    def map_plot(self, points, ab, current_pr=None):
        """
        Отрисовка карты
        :param points:
        :param ab:
        :param current_pr:
        :return:
        """
        for ax in self.mapPlot.canvas.figure.axes:
            #ax.set_xscale('linear')
            #ax.set_yscale('linear')   # Чтобы не было warning non-linear
            ax.clear()

        self.mapPlot.canvas.figure.clf()
        self.mapPlot.ax = self.mapPlot.figure.add_subplot(111)

        # отрисовка среза
        if self.cube_data is not None:
            z_value = self.verticalSliderMap.value()
            mask = self.cube_data[:, 2] == z_value
            slice_pts = self.cube_data[mask]
            if len(slice_pts) <= 10:
                print(f"Нет данных на глубине z = {z_value}")
                return
            xx = slice_pts[:, 0]
            yy = slice_pts[:, 1]
            rho = slice_pts[:, 3]
            # Интерполяция
            grid_res = 100
            xi = np.linspace(xx.min(), xx.max(), grid_res)
            yi = np.linspace(yy.min(), yy.max(), grid_res)
            Xi, Yi = np.meshgrid(xi, yi)

            log_rho = np.log10(rho)
            log_rho_grid = griddata((xx, yy), log_rho, (Xi, Yi), method='cubic')
            rho_grid = 10 ** log_rho_grid

            if self.cross_section_auto_value_color_bar:
                v_min = np.nanmin(rho_grid)
                v_max = np.nanmax(rho_grid)
            else:
                v_min = self.cross_section_min_value_colorbar
                v_max = self.cross_section_max_value_colorbar
            cmap = matplotlib.colormaps[self.cross_section_color_palette]
            mesh = self.mapPlot.ax.pcolormesh(Xi, Yi, rho_grid,
                                              norm=LogNorm(vmin=v_min, vmax=v_max),
                                              shading='nearest', cmap=cmap)
            divider = make_axes_locatable(self.mapPlot.ax)
            cax = divider.append_axes("right", size="5%", pad=0.1)
            cbar = self.mapPlot.figure.colorbar(mesh, cax=cax,
                                                ticks=LogLocator(subs=range(10)),
                                                format=ticker.LogFormatterMathtext(labelOnlyBase=False),
                                                label='Удельное сопротивление (Ом·м)',
                                                fraction=0.03, pad=0.05, extend='both')

            self.mapPlot.ax.set_title(f'Горизонтальный срез на {z_value} м')

        for coord in ab:
            a, b = coord
            ax, ay, az = a
            bx, by, bz = b
            self.mapPlot.ax.plot([ax, bx], [ay, by], 'ko-', linewidth=2, markersize=5)
            if self.map_section_is_view_pickets_label:
                self.mapPlot.ax.annotate('A', xy=(ax, ay), xytext=(0, 10), textcoords='offset points', ha='center',
                                         va='center', fontsize=12)
                self.mapPlot.ax.annotate('B', xy=(bx, by), xytext=(0, 10), textcoords='offset points', ha='center',
                                         va='center', fontsize=12)

        x = [p.coordinate.x for p in points]
        y = [p.coordinate.y for p in points]
        pr = [p.pr for p in points]
        pk = [p.pk for p in points]
        colors = [1 if p == current_pr else 0 for p in pr]

        self.mapPlot.ax.scatter(x, y, c=colors, cmap='plasma', s=15, edgecolors='k')
        if self.map_section_is_view_pickets_label:
            for i in [0, len(pr) - 1]:
                self.mapPlot.ax.annotate(f'Pr.{pr[i]}_Pk.{pk[i]}', xy=(x[i], y[i]), xytext=(0, 10),
                                         textcoords='offset points',
                                         ha='center', va='center', fontsize=8)
            for i in range(1, len(pk)):
                if pr[i] != pr[i - 1]:
                    self.mapPlot.ax.annotate(f'Pr.{pr[i]}_Pk.{pk[i]}', xy=(x[i], y[i]), xytext=(0, 10),
                                             textcoords='offset points', ha='center', va='center', fontsize=8)
                    self.mapPlot.ax.annotate(f'Pr.{pr[i - 1]}_Pk.{pk[i - 1]}', xy=(x[i - 1], y[i - 1]), xytext=(0, 10),
                                             textcoords='offset points', ha='center', va='center', fontsize=8)

        self.mapPlot.ax.grid()
        self.mapPlot.ax.set_aspect('equal')

        self.mapPlot.ax.set_xlabel('x, m')
        self.mapPlot.ax.set_ylabel('y, m')
        self.mapPlot.figure.tight_layout()

        self.mapPlot.figure.canvas.draw_idle()

    @staticmethod
    def set_color_table_item_by_fix(item, fix):
        color = QBrush(BLUE_COLOR if fix else YELLOW_COLOR)
        item.setBackground(color)

    def fill_table_model_only_value(self, rho, h):
        for i, r in enumerate(rho):
            self.tableModel.item(i, 0).setText(f'{np.exp(r):.2f}')
        for i, v in enumerate(h):
            self.tableModel.item(i, 1).setText(f'{v:.2f}')
        z = np.insert(np.cumsum(h), 0, 0.0)
        for i in range(len(z)):
            self.tableModel.item(i, 2).setText(f'{z[i]:.2f}')

    def fill_table_model_environment(self, rho, rho_min, rho_max, rho_fix, h, h_min, h_max, h_fix):
        n_layer = len(rho)
        # значения и фиксы
        self.tableModel.clearContents()
        self.tableModel.setRowCount(n_layer)

        for i, (r, f) in enumerate(zip(rho, rho_fix)):
            q_item = QTableWidgetItem(f'{np.exp(r):.2f}')
            MainGui.set_color_table_item_by_fix(q_item, f)
            self.tableModel.setItem(i, 0, q_item)

        for i, (hv, f) in enumerate(zip(h, h_fix)):
            q_item = QTableWidgetItem(f'{hv:.2f}')
            MainGui.set_color_table_item_by_fix(q_item, f)
            self.tableModel.setItem(i, 1, q_item)

        z = np.insert(np.cumsum(h), 0, 0.0)
        for i in range(len(z)):
            q_item = QTableWidgetItem(f'{z[i]:.2f}')
            self.tableModel.setItem(i, 2, q_item)

        # границы
        self.tableModelBorders.clearContents()
        self.tableModelBorders.setRowCount(n_layer)
        for i, (mi, ma) in enumerate(zip(rho_min, rho_max)):
            q_item_min = QTableWidgetItem(f'{np.exp(mi):.2f}')
            q_item_max = QTableWidgetItem(f'{np.exp(ma):.2f}')
            self.tableModelBorders.setItem(i, 0, q_item_min)
            self.tableModelBorders.setItem(i, 1, q_item_max)

        for i, (mi, ma) in enumerate(zip(h_min, h_max)):
            q_item_min = QTableWidgetItem(f'{mi:.2f}')
            q_item_max = QTableWidgetItem(f'{ma:.2f}')
            self.tableModelBorders.setItem(i, 2, q_item_min)
            self.tableModelBorders.setItem(i, 3, q_item_max)

    def get_model_into_table(self):
        """Изменение модели слоев из таблицы"""
        rho_list = np.zeros(self.tableModel.rowCount())

        for i in range(self.tableModel.rowCount()):
            item = self.tableModel.item(i, 0)
            rho_list[i] = np.log(float(item.text()))

        h_list = np.zeros(self.tableModel.rowCount() - 1)
        for i in range(self.tableModel.rowCount() - 1):
            item = self.tableModel.item(i, 1)
            h_list[i] = float(item.text())
        return rho_list, h_list

    def get_model_borders_into_table(self):
        """Изменение модели границ слоев из таблицы"""
        rho_list_min = np.zeros(self.tableModelBorders.rowCount())
        rho_list_max = np.zeros(self.tableModelBorders.rowCount())
        for i in range(self.tableModelBorders.rowCount()):
            item_min = self.tableModelBorders.item(i, 0)
            item_max = self.tableModelBorders.item(i, 1)
            rho_list_min[i] = np.log(float(item_min.text()))
            rho_list_max[i] = np.log(float(item_max.text()))

        h_list_min = np.zeros(self.tableModelBorders.rowCount() - 1)
        h_list_max = np.zeros(self.tableModelBorders.rowCount() - 1)
        for i in range(self.tableModelBorders.rowCount() - 1):
            item_min = self.tableModelBorders.item(i, 2)
            item_max = self.tableModelBorders.item(i, 3)
            h_list_min[i] = float(item_min.text())
            h_list_max[i] = float(item_max.text())
        return rho_list_min, rho_list_max, h_list_min, h_list_max

    def _request_calculation(self, kind):
        if self._calculation_kind:
            if kind == self._calculation_kind:
                self.stop_requested.emit()
            return
        profile = self.get_selected_profile()
        if not profile:
            return
        keys = []
        for index in self.tablePickets.selectionModel().selectedRows():
            item = self.tablePickets.item(index.row(), 0)
            if item is not None:
                keys.append((int(profile), int(item.text())))
        if keys:
            self.calculation_requested.emit(kind, list(dict.fromkeys(keys)))

    def _request_profile_calculation(self, kind):
        combo = self.comboBoxSelectProfile
        if self._calculation_kind or not combo.count():
            return
        profiles = [combo.itemText(i) for i in range(combo.count())]
        selected = self.show_select_profiles(profiles, title=f'{kind.title()} profiles', all_checked=True)
        if selected:
            self.profiles_requested.emit(kind, selected)

    def set_calculation_kind(self, kind):
        self._calculation_kind = kind
        self.enable_gui_element(kind is None)
        for operation, button in self._calculation_buttons.items():
            active = operation == kind
            button.setText('Stop' if active else operation.title())
            button.setToolTip('Stop calculation' if active else self.calculation_tip)
            button.setEnabled(active or kind is None)

    def show_stopping(self):
        button = self._calculation_buttons[self._calculation_kind]
        button.setText('Stopping…')
        button.setEnabled(False)

    def closeEvent(self, event):
        if self._calculation_kind:
            event.ignore()
            self.calculation_close_requested.emit()
        else:
            super().closeEvent(event)

    def progress_bar_initial_settings(self, begin: int, end: int):
        self.progressBar.setMinimum(begin)
        self.progressBar.setMaximum(end)
        self.progressBar.setValue(begin)

    def progress_bar_iteration(self):
        self.progressBar.setValue(self.progressBar.value() + 1)

    def enable_gui_element(self, lock: bool):
        self.tablePickets.setEnabled(lock)
        self.tableModel.setEnabled(lock)
        self.tableModelBorders.setEnabled(lock)

        self.comboBoxSelectProfile.setEnabled(lock)
        self.edLoopArea.setEnabled(lock)
        self.edLoopHeight.setEnabled(lock)
        self.spinBoxEndTime.setEnabled(lock)
        self.spinBoxBeginTime.setEnabled(lock)
        self.checkBoxUseRobustError.setEnabled(lock)
        self.checkBoxIgnoreInvertedValue.setEnabled(lock)
        self.checkBoxVCI.setEnabled(lock)

        self.btnBeginTimeApply.setEnabled(lock)
        self.btnEndTimeApply.setEnabled(lock)

        self.btnLoopAreaApply.setEnabled(lock)
        self.btnLoopHeightApply.setEnabled(lock)

        self.comboBoxSelectInverseMethods.setEnabled(lock)

        self.btnLoad.setEnabled(lock)
        self.btnSaveData.setEnabled(lock)
        self.btnDirectProblem.setEnabled(lock)
        self.btnInverseProblem.setEnabled(lock)
        self.btnPlotCrossSection.setEnabled(lock)
        self.brnSelectFilters.setEnabled(lock)

        self.spinBoxMaxIteration.setEnabled(lock)

        self.btnSmoothModelBoth.setEnabled(lock)
        self.btnSmoothModelRho.setEnabled(lock)
        self.btnSmoothModelThickness.setEnabled(lock)

        self.btnCreateVCILayers.setEnabled(lock)
        self.btnAddLayer.setEnabled(lock)
        self.btnDeleteLayer.setEnabled(lock)
        self.btnCopyModel.setEnabled(lock)
        self.btnCopyModelBorders.setEnabled(lock)
        self.btnPasteModel.setEnabled(lock)
        self.btnPasteModelForAll.setEnabled(lock)
        self.menuBar().setEnabled(lock)
        self.tab_widget.setEnabled(lock)
        self.checkBoxTablePicketsAdvanceColumnView.setEnabled(lock)

    def cross_section_settings_view(self) -> bool:
        """
        Вызов окна настроек разреза
        :return:
        """
        init_value = (self.cross_section_auto_value_color_bar, self.cross_section_auto_value_altitude,
                      self.cross_section_min_value_colorbar, self.cross_section_max_value_colorbar,
                      self.cross_section_min_value_altitude, self.cross_section_max_value_altitude,
                      self.cross_section_reversed, self.cross_section_error_view, self.cross_section_pk_label_view)
        dialog = CrossSectionSettingsDialog(self.centralwidget, init_value)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            result = dialog.get_values()
            self.cross_section_auto_value_color_bar = result[0]
            self.cross_section_auto_value_altitude = result[1]
            self.cross_section_min_value_colorbar = result[2]
            self.cross_section_max_value_colorbar = result[3]
            self.cross_section_min_value_altitude = result[4]
            self.cross_section_max_value_altitude = result[5]
            self.cross_section_reversed = result[6]
            self.cross_section_error_view = result[7]
            self.cross_section_pk_label_view = result[8]
            return True
        else:
            return False

    def map_section_settings_view(self) -> bool:
        """
        checkBoxAutoColorBar - initial_values[0]
        checkBoxRelativeDepths - initial_values[1]
        minValueColorBar - initial_values[2]
        maxValueColorBar - initial_values[3]
        checkBoxViewPicketsLabel - initial_values[4]
        :return:
        """
        init_value = (self.cross_section_auto_value_color_bar, self.map_section_is_relative_depths,
                      self.cross_section_min_value_colorbar, self.cross_section_max_value_colorbar,
                      self.map_section_is_view_pickets_label)
        dialog = MapSectionSettingsDialog(self.centralwidget, init_value)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            result = dialog.get_values()
            self.cross_section_auto_value_color_bar = result[0]
            self.map_section_is_relative_depths = result[1]
            self.cross_section_min_value_colorbar = result[2]
            self.cross_section_max_value_colorbar = result[3]
            self.map_section_is_view_pickets_label = result[4]
            return True
        else:
            return False

    def table_picket_hidden_column(self):
        # видимость
        self.tablePickets.setColumnHidden(1, self.checkBoxTablePicketsAdvanceColumnView.isChecked())
        self.tablePickets.setColumnHidden(2, self.checkBoxTablePicketsAdvanceColumnView.isChecked())
        self.tablePickets.setColumnHidden(3, not self.checkBoxTablePicketsAdvanceColumnView.isChecked())
        self.tablePickets.setColumnHidden(4, not self.checkBoxTablePicketsAdvanceColumnView.isChecked())
        self.tablePickets.setColumnHidden(5, not self.checkBoxTablePicketsAdvanceColumnView.isChecked())
        self.tablePickets.setColumnHidden(6, not self.checkBoxTablePicketsAdvanceColumnView.isChecked())
        self.tablePickets.setColumnHidden(7, not self.checkBoxTablePicketsAdvanceColumnView.isChecked())

