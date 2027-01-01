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


import logging
import os
import threading
import time
from copy import deepcopy
from multiprocessing import Pool
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QSettings, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

from . import utils
from .calculations import native_cpu
from .calculations.calculation_job import run_calculation_job
from .main_gui import MainGui
from .models import SurveyData, ModelEnvironment, PointSounding


def auto_fitting_srcpts_worker(args: tuple[PointSounding, int, float]):
    point, reference_srcpts, rmsre_threshold = args
    point.auto_fitting_srcpts(reference_srcpts, rmsre_threshold)
    point.error_value_calculate()
    return point


class CalculationThread(QThread):
    result_ready = Signal(object)
    iteration_ready = Signal(object)
    processes_started = Signal(int)

    def __init__(self, points, kind, interactive, max_processes, export_curve):
        super().__init__()
        self.points = deepcopy(points)
        self.kind = kind
        self.interactive = interactive
        self.max_processes = max_processes
        self.export_curve = export_curve
        self.stop_requested = threading.Event()
        self.error = None
        self.expected = {(p.pr, p.pk) for p in points}
        self.accepted = set()

    def run(self):
        try:
            run_calculation_job(
                self.points, self.kind, interactive=self.interactive, max_processes=self.max_processes,
                is_cancelled=self.stop_requested.is_set, on_result=self.result_ready.emit,
                on_iteration=self.iteration_ready.emit, on_processes_started=self.processes_started.emit,
            )
        except Exception as exc:
            logging.exception('Calculation failed')
            details = str(exc).strip() or type(exc).__name__
            self.error = details.splitlines()[-1]


class MainController(QObject):
    copied_model_environment: ModelEnvironment | None
    current_row_in_table: int
    MAX_PROCESS_LIMIT: int

    def __init__(self, version):
        super().__init__()
        self._calculation_worker = None
        self._close_pending = False
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(250)
        self._status_timer.timeout.connect(self._update_status)
        QApplication.instance().aboutToQuit.connect(self._shutdown)
        self.model = SurveyData()
        self.view = MainGui()
        self.view.setWindowTitle(f'InverseEmPy1D [{version}]')
        self.settings = QSettings('InverseEmPy1D', 'InverseEmPy1D')
        saved = self.settings.value('calculation/backend', 'empymod', type=str)
        self.backend = os.environ.get('INVERSEEMPY1D_BACKEND', saved).strip().lower()
        if self.backend not in self.view.backend_actions:
            self.backend = 'empymod'
        self.view.backend_actions[self.backend].setChecked(True)
        self.cpu_count = os.cpu_count() or 1
        default_limit = min(30, self.cpu_count)
        try:
            limit = int(self.settings.value('calculation/max_processes', default_limit))
        except (TypeError, ValueError):
            limit = default_limit
        self._set_process_limit(limit)
        self._connect_signals()

        self.current_row_in_table = -1
        self.copied_model_environment = None
        self.INVERSE_METHOD = 'L-BFGS-B'
        self.MAX_ITERATIONS = 30

        self.path_to_file = ''
        self.vci_check = False

        self.filters_path = Path(__file__).with_name('filters')
        with self.filters_path.open('r', encoding='utf-8') as f:
            filt = [line.strip() for line in f]
        self.dlf_filters = filt
        self.view.lblHtArg.setText(f'Hankel: {self.dlf_filters[0]}')
        self.view.lblFtArg.setText(f'Fourier: {self.dlf_filters[1]}')

        logging.basicConfig(level=logging.INFO, filename='log.log', format='%(asctime)s %(levelname)s %(message)s',
                            encoding='utf-8', filemode='w')

    def _connect_signals(self):
        # кнопки

        # Загрузка, сохранение
        self.view.btnLoad.clicked.connect(self.load_data)
        self.view.btnSaveData.clicked.connect(self.save_data)

        self.view.calculation_requested.connect(self._calculate_selection)
        self.view.profiles_requested.connect(self._calculate_profiles)
        self.view.stop_requested.connect(self._stop_calculation)
        self.view.calculation_close_requested.connect(self._close_after_calculation)

        # фильтры
        self.view.brnSelectFilters.clicked.connect(self.select_filters)

        # Настройка срезов времен
        self.view.btnBeginTimeApply.clicked.connect(self.set_begin_index_time_for_selected)
        self.view.btnEndTimeApply.clicked.connect(self.set_end_index_time_for_selected)

        # Отрисовка разреза
        self.view.btnPlotCrossSection.clicked.connect(self.cross_section_plot)

        # Сглаживание разреза
        self.view.btnSmoothModelThickness.clicked.connect(self.smooth_model_thickness)
        self.view.btnSmoothModelRho.clicked.connect(self.smooth_model_rho)
        self.view.btnSmoothModelBoth.clicked.connect(self.smooth_model_both)

        # настройки разреза
        self.view.btnCrossSectionSettings.clicked.connect(self.cross_section_settings)

        # Кнопки редактирования моделей
        self.view.btnAddLayer.clicked.connect(self.add_layer)
        self.view.btnDeleteLayer.clicked.connect(self.delete_layer)
        self.view.btnCopyModel.clicked.connect(self.copy_model)
        self.view.btnCopyModelBorders.clicked.connect(self.copy_model_borders)
        self.view.btnPasteModel.clicked.connect(self.paste_model)
        self.view.btnPasteModelForAll.clicked.connect(self.paste_model_to_all)
        self.view.btnCreateVCILayers.clicked.connect(self.create_vci_model)

        # Выбор профиля и пикета
        self.view.comboBoxSelectProfile.activated.connect(self.change_current_profile)
        self.view.tablePickets.itemSelectionChanged.connect(self.picket_table_clicked)

        # выбор метода инверсии
        self.view.comboBoxSelectInverseMethods.activated.connect(self.select_inverse_method)

        # текстовые поля
        self.view.btnLoopAreaApply.clicked.connect(self.set_loop_area)
        self.view.btnLoopHeightApply.clicked.connect(self.set_loop_height)

        # изменение модели
        self.view.tableModel.cellClicked.connect(self.change_model_layer_controller)
        self.view.tableModelBorders.cellClicked.connect(self.change_model_layer_border_controller)

        # чекбоксы
        self.view.checkBoxUseRobustError.clicked.connect(self.set_use_robust_value)
        self.view.checkBoxIgnoreInvertedValue.clicked.connect(self.set_ignore_negative_value)
        self.view.checkBoxVCI.clicked.connect(self.set_vci_value)
        self.view.checkBoxTablePicketsAdvanceColumnView.clicked.connect(self.checkbox_table_picket_advance_column_view_check)

        self.view.check_box_curves_plot_log_y.clicked.connect(self.checkbox_curves_plot_log_y_check)

        # карта
        self.view.tab_widget.currentChanged.connect(self.tab_widget_page_change)
        self.view.btnDrawMap.clicked.connect(self.map_plot)
        self.view.btnExcludingProfiles.clicked.connect(self.excluding_profiles_for_map_plot)
        self.view.btnMapSectionSettings.clicked.connect(self.map_section_settings)
        self.view.btnPrepareData.clicked.connect(self.prepare_data_for_map_section)
        self.view.verticalSliderMap.valueChanged.connect(self.on_map_vertical_slider_moved)

        # menu
        self.view.backend_group.triggered.connect(self.select_backend)
        self.view.actionMaxProcesses.triggered.connect(self.select_process_limit)
        # export
        self.view.actionExport_to_ZondTEM1D.triggered.connect(self.export_to_zond_tem_1d)
        self.view.actionExport_results_to_text_dat.triggered.connect(self.export_model_by_pr_to_text)
        self.view.actionExport_results_by_horizontal_slice_to_text_dat.triggered.connect(self.export_current_view_map_to_text)

        self.view.actionVCI_alpha.triggered.connect(self.alpha_vci_value_dialog)
        self.view.actionSrcpts.triggered.connect(self.srcpts_value_dialog)
        self.view.actionAuto_fitting_srcpts.triggered.connect(self.auto_fitting_srcpts_process)

        self.view.actionTurn_off_0_01_ms.triggered.connect(self.turn_off_dialog)

        self.view.actionColorMap.triggered.connect(self.colormap_dialog)

    def load_data(self):
        """
        Загрузка наблюденных данных
        :return:
        """
        prev_path = self.path_to_file
        self.path_to_file = self.view.open_file_dialog('Select file with data', '*.emp')
        if self.path_to_file:
            try:
                self.view.fill_path_label(self.path_to_file)
                self.model.load_data(self.path_to_file)
                for point in self.model.points:
                    point.backend = self.backend
                    point.hankel_func_arg, point.fourier_func_arg = self.dlf_filters
                self.model.current_index = -1
                self.current_row_in_table = -1

                self.view.time_pseudo_section.reset_channel_visibility()
                self.view.fill_combo_box_select_profile(self.model.get_profile_list())
                self.change_current_profile()

                self.view.edLoopArea.setText(str(self.model.points[0].loop_area))
                self.view.edLoopHeight.setText(str(self.model.points[0].loop_height))
                self.view.checkBoxVCI.setChecked(self.model.points[0].vci)

                self.view.checkBoxUseRobustError.setChecked(self.model.points[0].use_robust)
                self.view.checkBoxIgnoreInvertedValue.setChecked(self.model.points[0].ignore_negative_value)
                self.view.spinBoxBeginTime.setValue(0)
                self.view.spinBoxEndTime.setValue(len(self.model.points[0].times) - 1)
                self.view.spinBoxEndTime.setMaximum(len(self.model.points[0].times) - 1)
                self.view.spinBoxMaxIteration.setValue(self.MAX_ITERATIONS)

                self.view.fill_vci_alpha_coefficient_menu(self.model.points[0].alpha_coefficient_tikhonov)

                self.view.fill_srcpts_menu(self.model.points[0].src_pts)

            except Exception as e:
                self.view.show_error(f'Load error: {str(e)}')
        else:
            self.path_to_file = prev_path

    def save_data(self):
        self.path_to_file = self.view.save_file_dialog('Select filename for save', '*.emp')
        if self.path_to_file:
            try:
                self.model.save_data(self.path_to_file)
                self.view.fill_path_label(self.path_to_file)
                self.view.show_information('Project saved')

            except Exception as e:
                self.view.show_error(f'Save error: {str(e)}')

    def change_current_profile(self):
        # текущий профиль из комбобокса
        profile = self.view.get_selected_profile()
        if not profile:
            self.view.fill_table_pickets([])
            self.pseudo_curves_plot()
            return
        current_profile = int(profile)
        # получение списка пикетов из текущего профиля
        pickets_list = self.model.get_picket_list(current_profile)
        # заполнение
        dict_list_data = []
        for pk in pickets_list:
            p = self.model.get_point(current_profile, pk)
            dict_list_data.append({
                'pk': p.pk,
                'error': p.error_value * 100,
                'area': p.loop_area,
                'height': p.loop_height,
                'src_pts': p.src_pts,
                'begin_time': p.begin_time,
                'end_time': p.end_time
            })
        # заполняем таблицу пикетов
        self.view.fill_table_pickets(dict_list_data)
        # отрисуем разрез текущего профиля
        self.cross_section_plot()
        # карта
        self.map_plot()
        self.pseudo_curves_plot()

    def update_table_picket(self):
        pr = int(self.view.comboBoxSelectProfile.currentText())
        selected_indexes = self.view.tablePickets.selectionModel().selectedRows()
        for index in selected_indexes:
            row = index.row()
            pk = int(self.view.tablePickets.item(row, 0).text())
            point = self.model.get_point(pr, pk)

            self.view.tablePickets.item(row, 1).setText(f'{point.error_value * 100:.2f}')
            self.view.tablePickets.item(row, 3).setText(f'{point.loop_area:.2f}')
            self.view.tablePickets.item(row, 4).setText(f'{point.loop_height:.2f}')
            self.view.tablePickets.item(row, 5).setText(f'{point.src_pts:d}')
            self.view.tablePickets.item(row, 6).setText(f'{point.begin_time:d}')
            self.view.tablePickets.item(row, 7).setText(f'{point.end_time:d}')

    def picket_table_clicked(self):
        row = self.view.tablePickets.currentRow()
        if row < 0:
            print('нет данных в таблице')
            return

        pk = self.view.tablePickets.item(row, 0)
        if pk is None:
            print('нет данных ячейке')
            return
        self.change_current_picket()

    def curves_plot(self):
        if self.model.current_index == -1:
            return
        if self.view.tab_widget.currentIndex() != 0:
            return
        self.view.curves_plot(self.model.current_point().times,
                              self.model.current_point().observed_curve,
                              self.model.current_point().theory_curve,
                              self.model.current_point().begin_time,
                              self.model.current_point().end_time,
                              self.model.current_point().error_value * 100)

    def change_current_picket(self):
        self.current_row_in_table = self.view.tablePickets.currentRow()
        pk = self.view.tablePickets.item(self.current_row_in_table, 0)
        curr_pk = int(pk.text())
        curr_pr = int(self.view.comboBoxSelectProfile.currentText())

        self.model.select_current_index(curr_pr, curr_pk)
        if self.model.current_index == -1:
            print('Нет такого профиля и пикета')
            return

        # Рисунок
        self.curves_plot()

        # модель
        self.fill_table_model_environment()
        # текущее значение begin end
        self.view.spinBoxBeginTime.setValue(self.model.current_point().begin_time)
        self.view.spinBoxEndTime.setValue(self.model.current_point().end_time)

        self.view.edLoopHeight.setText(f'{self.model.current_point().loop_height}')
        self.view.edLoopArea.setText(f'{self.model.current_point().loop_area}')

        # src pts
        self.view.fill_srcpts_menu(self.model.current_point().src_pts)

    def fill_table_model_environment(self):
        self.view.fill_table_model_environment(self.model.current_point().model_environment.rho_value,
                                               self.model.current_point().model_environment.rho_value_min,
                                               self.model.current_point().model_environment.rho_value_max,
                                               self.model.current_point().model_environment.rho_value_fix,
                                               self.model.current_point().model_environment.thickness_value,
                                               self.model.current_point().model_environment.thickness_value_min,
                                               self.model.current_point().model_environment.thickness_value_max,
                                               self.model.current_point().model_environment.thickness_value_fix)

    def set_loop_area(self):
        if self.model.current_index == -1:
            return
        pr = int(self.view.comboBoxSelectProfile.currentText())
        selected_indexes = self.view.tablePickets.selectionModel().selectedRows()
        if not selected_indexes:
            return
        area = self.view.edLoopArea.text()
        area_float = utils.try_str_to_float(area)
        if area_float is None:
            return
        self.view.enable_gui_element(False)  # lock gui

        for row in selected_indexes:
            pk = int(self.view.tablePickets.item(row.row(), 0).text())
            point_index = self.model.get_index(pr, pk)
            self.model.points[point_index].loop_area = area_float

        self.change_current_picket()
        self.update_table_picket()
        self.view.enable_gui_element(True)  # unlock gui

    def set_loop_height(self):
        if self.model.current_index == -1:
            return
        pr = int(self.view.comboBoxSelectProfile.currentText())
        selected_indexes = self.view.tablePickets.selectionModel().selectedRows()
        if not selected_indexes:
            return
        height = self.view.edLoopHeight.text()
        height_float = utils.try_str_to_float(height)
        if height_float is None:
            return
        self.view.enable_gui_element(False)  # lock gui

        for row in selected_indexes:
            pk = int(self.view.tablePickets.item(row.row(), 0).text())
            point_index = self.model.get_index(pr, pk)
            self.model.points[point_index].loop_height = height_float

        self.change_current_picket()
        self.update_table_picket()
        self.view.enable_gui_element(True)  # unlock gui

    def set_begin_end_for_all(self):
        """
        Изменение диапазона времен для всех точек
        :return:
        """
        if self.view.show_question_yes_no('Are yo sure?', 'Apply for all?'):
            self.view.enable_gui_element(False)  # lock gui
            begin = self.view.spinBoxBeginTime.value()
            end = self.view.spinBoxEndTime.value()
            self.model.set_begin_end_index_times_for_all(begin, end)
            self.view.enable_gui_element(True)  # unlock gui

    def set_begin_index_time_for_selected(self):
        """
        Изменение диапазона времен для выбранных точек
        :return:
        """
        if self.model.current_index == -1:
            return
        pr = int(self.view.comboBoxSelectProfile.currentText())
        selected_indexes = self.view.tablePickets.selectionModel().selectedRows()
        if not selected_indexes:
            return
        begin = self.view.spinBoxBeginTime.value()
        self.view.enable_gui_element(False)  # lock gui

        for row in selected_indexes:
            pk = int(self.view.tablePickets.item(row.row(), 0).text())
            point_index = self.model.get_index(pr, pk)
            self.model.points[point_index].set_begin_index_times(begin)

        self.change_current_picket()
        self.update_table_picket()
        self.view.enable_gui_element(True)  # unlock gui

    def set_end_index_time_for_selected(self):
        """
        Изменение диапазона времен для выбранных точек
        :return:
        """

        if self.model.current_index == -1:
            return
        pr = int(self.view.comboBoxSelectProfile.currentText())
        selected_indexes = self.view.tablePickets.selectionModel().selectedRows()
        if not selected_indexes:
            return
        end = self.view.spinBoxEndTime.value()
        self.view.enable_gui_element(False)  # lock gui

        for row in selected_indexes:
            pk = int(self.view.tablePickets.item(row.row(), 0).text())
            point_index = self.model.get_index(pr, pk)
            self.model.points[point_index].set_end_index_times(end)

        self.change_current_picket()
        self.update_table_picket()
        self.view.enable_gui_element(True)  # unlock gui

    def set_turn_off(self, value):
        for p in self.model.points:
            p.turn_off = value

    def set_use_robust_value(self):
        """
        Установка использования робастной оценки для расчета ошибки
        :return:
        """
        flag = self.view.checkBoxUseRobustError.isChecked()
        self.model.set_use_robust_flag(flag)

    def set_ignore_negative_value(self):
        """
        Установка игнорировать негативные значения кривой
        :return:
        """
        flag = self.view.checkBoxIgnoreInvertedValue.isChecked()
        self.model.set_ignore_negative_value_flag(flag)

    def set_vci_value(self):
        flag = self.view.checkBoxVCI.isChecked()
        self.vci_check = flag
        self.model.set_vci_flag(flag)
        if self.current_row_in_table != -1:
            self.fill_table_model_environment()

    @Slot(str, list)
    def _calculate_selection(self, kind, keys):
        selected = set(keys)
        points = [p for p in self.model.points if (p.pr, p.pk) in selected]
        single = len(points) == 1
        self._start_calculation(points, kind, interactive=single and kind == 'inverse', export_curve=single)

    @Slot(str, list)
    def _calculate_profiles(self, kind, profiles):
        selected = set(map(int, profiles))
        points = [p for p in self.model.points if p.pr in selected]
        self._start_calculation(points, kind)

    def _start_calculation(self, points, kind, *, interactive=False, export_curve=False):
        if not points or self._calculation_worker is not None:
            return
        if not self._backend_available(self.backend, points):
            return
        if len({(p.pr, p.pk) for p in points}) != len(points):
            self.view.show_error('Duplicate profile and picket numbers')
            return
        if kind == 'inverse':
            self.select_inverse_method()

        table = self.view.tablePickets
        profile = self.view.get_selected_profile()
        self._rows = {(int(profile), int(table.item(row, 0).text())): row
                      for row in range(table.rowCount()) if profile and table.item(row, 0)}
        if interactive:
            row = self._rows[(points[0].pr, points[0].pk)]
            self.view.tab_widget.setCurrentIndex(0)
            table.setCurrentCell(row, 0)
            self.change_current_picket()

        worker = CalculationThread(points, kind, interactive, self.MAX_PROCESS_LIMIT, export_curve)
        queued = Qt.ConnectionType.QueuedConnection
        worker.result_ready.connect(self._apply_result, queued)
        worker.iteration_ready.connect(self._show_iteration, queued)
        worker.processes_started.connect(self._show_processes, queued)
        worker.finished.connect(self._finish_calculation, queued)
        self._calculation_worker = worker
        self._started_at = time.monotonic()
        self._last_draw = 0.0
        self._iterations = 0
        self._processes = 0
        self.view.set_calculation_kind(kind)
        self.view.progress_bar_initial_settings(0, self.MAX_ITERATIONS if interactive else len(points))
        self._update_status()
        self._status_timer.start()
        worker.start()

    @Slot(int)
    def _show_processes(self, count):
        if self.sender() is self._calculation_worker:
            self._processes = count
            self._update_status()

    def _update_status(self, state=None):
        worker = self._calculation_worker
        if worker is None:
            return
        if state is None:
            state = 'Stopping…' if worker.stop_requested.is_set() else worker.kind.title()
        elapsed = time.monotonic() - self._started_at
        self.view.statusbar.showMessage(
            f'{state}   {self.view.backend_actions[self.backend].text()}   '
            f'{len(worker.accepted)}/{len(worker.expected)} pickets   '
            f'{self._processes} {"process" if self._processes == 1 else "processes"}   {elapsed:.1f} s'
        )

    def _pending_point(self, result):
        worker = self._calculation_worker
        if worker is None or self.sender() is not worker or worker.stop_requested.is_set():
            return None
        if result.key not in worker.expected or result.key in worker.accepted:
            return None
        point = self.model.get_point(*result.key)
        if point is None:
            raise ValueError(f'Missing picket {result.key}')
        if result.theory_curve.shape != point.times.shape or not np.isfinite(result.theory_curve).all():
            raise ValueError(f'Invalid curve for {result.key}')
        if not np.isfinite(result.error_value):
            raise ValueError(f'Invalid error for {result.key}')
        if worker.kind == 'inverse':
            if (result.params is None or result.params.shape != point.get_param_models().shape
                    or not np.isfinite(result.params).all()):
                raise ValueError(f'Invalid model for {result.key}')
        return point

    def _set_row_result(self, key, error, status):
        row = self._rows.get(key)
        if row is not None:
            self.view.tablePickets.item(row, 1).setText(f'{100 * error:.2f}')
            self.view.tablePickets.item(row, 2).setText(status)

    @Slot(object)
    def _show_iteration(self, result):
        worker = self._calculation_worker
        if worker is None or not worker.interactive:
            return
        try:
            point = self._pending_point(result)
            if point is None:
                return
            self._iterations += 1
            self.view.progressBar.setValue(min(self._iterations, self.MAX_ITERATIONS))
            now = time.monotonic()
            if now - self._last_draw < 0.1:
                return
            self._last_draw = now
            n = len(point.get_param_rho())
            self.view.fill_table_model_only_value(result.params[:n], result.params[n:])
            self.view.curves_plot(point.times, point.observed_curve, result.theory_curve,
                                  point.begin_time, point.end_time, 100 * result.error_value)
            self._set_row_result(result.key, result.error_value, f'Iteration {self._iterations}')
        except Exception as exc:
            self._result_error(exc)

    @Slot(object)
    def _apply_result(self, result):
        try:
            point = self._pending_point(result)
            if point is None:
                return
            worker = self._calculation_worker
            if worker.kind == 'inverse':
                point.set_model_value(result.params)
            point.theory_curve = result.theory_curve
            point.error_value = result.error_value
            worker.accepted.add(result.key)
            self._set_row_result(result.key, point.error_value, 'Ready')
            if point is self.model.current_point():
                self.fill_table_model_environment()
                self.curves_plot()
            if not worker.interactive:
                self.view.progressBar.setValue(len(worker.accepted))
            self._update_status()
        except Exception as exc:
            self._result_error(exc)

    def _result_error(self, exc):
        logging.exception('Failed to apply calculation result')
        self._calculation_worker.error = str(exc) or type(exc).__name__
        self._stop_calculation()

    @Slot()
    def _stop_calculation(self):
        worker = self._calculation_worker
        if worker is not None and not worker.stop_requested.is_set():
            worker.stop_requested.set()
            self.view.show_stopping()
            self._update_status()

    @Slot()
    def _close_after_calculation(self):
        self._close_pending = True
        self._stop_calculation()

    @Slot()
    def _shutdown(self):
        worker = self._calculation_worker
        if worker is not None:
            worker.stop_requested.set()
            worker.wait()

    @Slot()
    def _finish_calculation(self):
        worker = self._calculation_worker
        if worker is None or self.sender() is not worker:
            return
        error = worker.error
        stopped = worker.stop_requested.is_set()
        complete = worker.accepted == worker.expected
        try:
            if worker.interactive and not complete:
                key = next(iter(worker.expected))
                point = self.model.get_point(*key)
                if point is not None:
                    self._set_row_result(key, point.error_value, 'Ready')
                    self.fill_table_model_environment()
                    self.curves_plot()
            if not stopped and not error:
                if not complete:
                    raise RuntimeError('Calculation ended with missing results')
                if worker.export_curve:
                    key = next(iter(worker.accepted))
                    np.savetxt('theoretical_curve.txt', self.model.get_point(*key).theory_curve)
                if worker.kind == 'inverse' and len(worker.accepted) > 1 and self.path_to_file:
                    self.model.save_data(self.path_to_file)
        except Exception as exc:
            logging.exception('Failed to finish calculation')
            error = str(exc) or type(exc).__name__
        finally:
            self._status_timer.stop()
            state = 'Stopped' if stopped else 'Completed'
            self._update_status('Error' if error else state)
            self.view.progress_bar_initial_settings(0, 100)
            self._calculation_worker = None
            worker.deleteLater()
            self.view.set_calculation_kind(None)
        if worker.accepted and not self._close_pending:
            self.pseudo_curves_plot()
        if self._close_pending:
            self.view.close()
        elif error:
            self.view.show_error(error)

    def cross_section_plot(self):
        """
        Отрисовка разреза
        :return:
        """
        if self.view.tab_widget.currentIndex() != 0:
            return
        profile = self.view.comboBoxSelectProfile.currentText()
        if not profile:
            return
        pr = int(profile)

        result = self.model.get_data_for_cross_section(pr, self.view.cross_section_reversed)
        if result is None:
            return
        (X, Z, rho_by_every_meter_2d), (distances, errors, pickets) = result
        rho_by_every_meter_2d = np.exp(rho_by_every_meter_2d)  # log(rho) -> rho

        self.view.cross_section_plot((X, Z, rho_by_every_meter_2d), (distances, errors, pickets))

    def map_plot(self):
        """
        отрисовка карты
        :return:
        """
        if self.model.points is None or len(self.model.points) == 0:
            return
        if self.view.tab_widget.currentIndex() != 1:
            return
        need_points = [p for p in self.model.points if p.pr not in self.view.map_section_excluding_profiles]
        ab = self.model.get_ab_coordinate_list()
        self.view.map_plot(need_points, ab, int(self.view.get_selected_profile()))

    def prepare_data_for_map_section(self):
        self.view.cube_data = self.model.get_cube_data_for_map(self.view.map_section_is_relative_depths, self.view.map_section_excluding_profiles)
        vmin = int(self.view.cube_data[:, 2].min())
        vmax = int(self.view.cube_data[:, 2].max())
        self.view.verticalSliderMap.blockSignals(True)
        self.view.verticalSliderMap.setRange(vmin, vmax)
        if self.view.map_section_is_relative_depths:
            self.view.verticalSliderMap.setValue(vmin)
            self.view.lblCurrentDepth.setText(f'{vmin}')
        else:
            self.view.verticalSliderMap.setValue(vmax)
            self.view.lblCurrentDepth.setText(f'{vmax}')
        self.view.verticalSliderMap.blockSignals(False)

    def excluding_profiles_for_map_plot(self):
        selected = self.view.show_select_profiles(self.model.get_profile_list(), 'Excluding profiles', False)
        selected = list(map(int, selected))
        self.view.map_section_excluding_profiles = selected

    def change_model_layer_controller(self):
        """
        Изменение значений в слоях модели
        :return:
        """
        if self.view.tableModel.rowCount() == 0:
            return
        rho_list, h_list = self.view.get_model_into_table()
        self.model.points[self.model.current_index].set_model_value(np.r_[rho_list, h_list])

    def change_model_layer_border_controller(self):
        """
        Изменение границ в слоях модели
        :return:
        """
        if self.view.tableModelBorders.rowCount() == 0:
            return
        rho_list_min, rho_list_max, h_list_min, h_list_max = self.view.get_model_borders_into_table()
        self.model.points[self.model.current_index].set_model_borders_value(
            rho_list_min, rho_list_max, h_list_min, h_list_max)

    def create_vci_model(self):
        """
        создать модель с увеличивающимся шагом h
        :return:
        """
        if self.model.current_index == -1:
            return
        first_layer_h, ok_pressed = QInputDialog.getDouble(None, 'Thickness, m', 'Input first layer h', value=3.0,
                                                           minValue=0.1, maxValue=100.0, step=1)
        if not ok_pressed:
            return

        progressive_coefficient, ok_pressed = QInputDialog.getDouble(None, 'Progression coefficient', 'Input k:',
                                                                     value=1.2, minValue=1, maxValue=3, step=0.1)
        if not ok_pressed:
            return

        n_layers, ok_pressed = QInputDialog.getInt(None, 'Layers number', 'Input layers number', value=7,
                                                   minValue=3, maxValue=20, step=1)
        if not ok_pressed:
            return

        self.model.current_point().create_vci_model(first_layer_h, progressive_coefficient, n_layers)
        self.fill_table_model_environment()

    def add_layer(self):
        """
        Добавить слой перед выбранным слоем
        :return:
        """
        if self.model.current_index == -1:
            return
        index = self.view.tableModel.currentRow()
        self.model.current_point().insert_layer(index)
        self.fill_table_model_environment()

    def delete_layer(self):
        """
        Удалить выбранный слой
        :return:
        """
        if self.model.current_index == -1:
            return
        index = self.view.tableModel.currentRow()
        self.model.current_point().delete_layer(index)
        self.fill_table_model_environment()

    def copy_model(self):
        """
        Скопировать модель в память
        :return:
        """
        if self.model.current_index == -1:
            return
        self.copied_model_environment = ModelEnvironment.copy_model(self.model.current_point().model_environment)

    def copy_model_borders(self):
        """
        Скопировать в память только границы модели
        :return:
        """
        if self.model.current_index == -1:
            return
        self.copied_model_environment = ModelEnvironment.copy_only_borders(self.model.current_point().model_environment)

    def paste_model(self):
        """
        Вставить модели в выбранные пикеты
        :return:
        """
        if self.copied_model_environment is None:
            return

        self.view.enable_gui_element(False)  # lock gui
        selected_indexes = self.view.tablePickets.selectedIndexes()
        selected_rows = list(set(index.row() for index in selected_indexes))

        pr = int(self.view.comboBoxSelectProfile.currentText())
        selected_pk = [-1] * len(selected_rows)
        for i, row in enumerate(selected_rows):
            picket = self.view.tablePickets.item(row, 0)
            selected_pk[i] = int(picket.text())

        selected_index_in_list = [-1] * len(selected_pk)
        for i, pk in enumerate(selected_pk):
            selected_index_in_list[i] = self.model.get_index(pr, pk)

        for i in selected_index_in_list:
            self.model.points[i].model_environment.paste_model(self.copied_model_environment)

        self.fill_table_model_environment()
        self.view.enable_gui_element(True)  # unlock gui

    def paste_model_to_all(self):
        """
        Вставить скопированную модель на всю базу
        :return:
        """
        if self.copied_model_environment is None:
            return

        if self.view.show_question_yes_no('Are yo sure?', 'Paste to all?'):
            self.view.enable_gui_element(False)  # lock gui
            self.view.progress_bar_initial_settings(0, len(self.model.points))
            for i in range(len(self.model.points)):
                self.view.progress_bar_iteration()
                self.model.points[i].model_environment.paste_model(self.copied_model_environment)
            self.fill_table_model_environment()
            self.view.enable_gui_element(True)  # unlock gui
            self.view.progressBar.setValue(0)

    def smooth_model(self, smooth_thickness: bool, smooth_rho: bool):
        if self._calculation_worker is not None or not self.model.points:
            return
        pr = int(self.view.comboBoxSelectProfile.currentText())
        if not self._backend_available(self.backend, (p for p in self.model.points if p.pr == pr)):
            return
        pk_list = self.model.get_picket_list(pr)

        value, ok_pressed = QInputDialog.getInt(
            None,
            'Window size',
            'Input window size:',
            value=3,
            minValue=3,
            maxValue=11,
            step=2
        )
        if ok_pressed and value < len(pk_list) and value % 2 == 1:

            self.view.enable_gui_element(False)  # lock gui
            self.model.smooth_model_both(pr, value, smooth_thickness=smooth_thickness, smooth_rho=smooth_rho)

            self.view.progressBar.setMinimum(0)
            self.view.progress_bar_initial_settings(0, len(pk_list) - 1)
            self.view.progressBar.setValue(0)

            for i in range(len(self.model.points)):
                if pr == self.model.points[i].pr:
                    self.model.points[i].direct_problem_calculate()
                    self.view.progress_bar_iteration()
                    QApplication.processEvents()

            self.view.progressBar.setValue(0)
            self.change_current_profile()
            self.view.enable_gui_element(True)  # unlock gui
            QApplication.processEvents()

    def smooth_model_thickness(self):
        self.smooth_model(smooth_thickness=True, smooth_rho=False)

    def smooth_model_rho(self):
        self.smooth_model(smooth_thickness=False, smooth_rho=True)

    def smooth_model_both(self):
        self.smooth_model(smooth_thickness=True, smooth_rho=True)

    def select_inverse_method(self):
        inverse_method = str(self.view.comboBoxSelectInverseMethods.currentText())
        self.MAX_ITERATIONS = int(self.view.spinBoxMaxIteration.value())
        for i in range(len(self.model.points)):
            if self.model.points[i] is not None:
                self.model.points[i].inverse_method = inverse_method
                self.model.points[i].max_iterations = self.MAX_ITERATIONS

    def export_to_zond_tem_1d(self):
        selected = self.view.show_select_profiles(self.model.get_profile_list())
        if selected:
            path_to_file = self.view.save_file_dialog('Select filename for save', '*.tdf')
            if path_to_file == '':
                return
            selected = list(map(int, selected))
            self.model.export_to_zond_tem_1d(path_to_file, selected)
            print(f'saved {path_to_file}')
            self.view.show_information('Export saved')

    def export_model_by_pr_to_text(self):
        selected = self.view.show_select_profiles(self.model.get_profile_list())
        if selected:
            path_to_file = self.view.save_file_dialog('Select filename for save', '*.dat')
            if path_to_file == '':
                return
            if path_to_file[-4:] != '.dat':
                path_to_file += '.dat'
            selected = list(map(int, selected))
            self.model.export_model_by_pr_to_text(path_to_file, selected, self.view.cross_section_reversed)
            self.view.show_information('Export saved')

    def export_current_view_map_to_text(self):
        if self.view.cube_data is None:
            return
        path_to_file = self.view.save_file_dialog('Select filename for save', '*.dat')
        if path_to_file == '':
            return
        if path_to_file[-4:] != '.dat':
            path_to_file += '.dat'

        z_value = self.view.verticalSliderMap.value()
        mask = self.view.cube_data[:, 2] == z_value
        slice_pts = self.view.cube_data[mask]
        if len(slice_pts) <= 10:
            print(f"Нет данных на глубине z = {z_value}")
            return
        xx = slice_pts[:, 0]
        yy = slice_pts[:, 1]
        rho = slice_pts[:, 3]
        path = path_to_file[0:-4] + f'_{z_value}.dat'
        with open(path, 'w') as f:
            f.write('X\tY\tRHO\tLOG_RHO\n')
            for x, y, z in zip(xx, yy, rho):
                f.write(f'{x}\t{y}\t{z}\t{np.log10(z)}\n')
            f.flush()

        path = path_to_file[0:-4] + '_points.dat'
        with open(path, 'w') as f:
            f.write('PR\tPK\tX\tY\tZ\n')
            need_points = [p for p in self.model.points if p.pr not in self.view.map_section_excluding_profiles]
            for p in need_points:
                temp = f'{p.pr}\t{p.pk}\t{p.coordinate.x}\t{p.coordinate.y}\t{p.coordinate.z}'
                f.write(temp + '\n')
            f.flush()
        print('saved points')
        self.view.show_information('Export saved')

    def cross_section_settings(self):
        res = self.view.cross_section_settings_view()
        if res:
            self.cross_section_plot()
            self.pseudo_curves_plot()

    def map_section_settings(self):
        res = self.view.map_section_settings_view()
        if res:
            self.prepare_data_for_map_section()

    def _backend_available(self, backend, points=()):
        if backend == 'native':
            try:
                native_cpu.library()
                for point in points:
                    native_cpu.check_geometry(point)
            except (RuntimeError, ValueError) as exc:
                self.view.show_error(str(exc))
                return False
        return True

    def select_backend(self, action):
        backend = action.data()
        if not self._backend_available(backend):
            self.view.backend_actions[self.backend].setChecked(True)
            return
        self.backend = backend
        for point in self.model.points:
            point.backend = backend
        self.settings.setValue('calculation/backend', backend)
        self.settings.sync()

    def _set_process_limit(self, value):
        self.MAX_PROCESS_LIMIT = max(1, min(value, self.cpu_count))
        self.view.actionMaxProcesses.setText(f'Max processes ({self.MAX_PROCESS_LIMIT})…')

    @Slot()
    def select_process_limit(self):
        value, accepted = QInputDialog.getInt(
            self.view, 'Max processes', f'Pickets to calculate in parallel (1–{self.cpu_count})',
            value=self.MAX_PROCESS_LIMIT, minValue=1, maxValue=self.cpu_count,
        )
        if accepted:
            self._set_process_limit(value)
            self.settings.setValue('calculation/max_processes', self.MAX_PROCESS_LIMIT)
            self.settings.sync()

    def select_filters(self):
        selected = self.view.show_select_filters(SurveyData.get_hankel_filter(), SurveyData.get_fourier_filter(), self.dlf_filters)
        if selected:
            self.dlf_filters = selected
            with self.filters_path.open('w', encoding='utf-8') as f:
                f.writelines(item + '\n' for item in self.dlf_filters)
            for p in self.model.points:
                p.hankel_func_arg = self.dlf_filters[0]
                p.fourier_func_arg = self.dlf_filters[1]

    def alpha_vci_value_dialog(self):
        if self.model.points is not None:
            val = self.model.points[0].alpha_coefficient_tikhonov
        else:
            val = 0.010
        value = self.view.show_alpha_coefficient_input(val)
        if value:
            self.model.set_alpha_coefficient(value)
            self.view.fill_vci_alpha_coefficient_menu(value)

    def srcpts_value_dialog(self):
        if self.model.points is not None:
            val = self.model.points[0].src_pts
        else:
            val = 7
        value = self.view.show_srcpts_input(val)
        if value:
            self.model.set_srcpts(value)
            self.view.fill_srcpts_menu(value)

    def auto_fitting_srcpts_process(self):
        if self._calculation_worker is not None or not self.model.points:
            return
        table = self.view.tablePickets
        rows = table.selectionModel().selectedRows()
        if not rows:
            return
        settings = self.view.show_auto_fitting_srcpts_input()
        if settings is None:
            return
        reference_srcpts, rmsre_threshold = settings
        pr = int(self.view.comboBoxSelectProfile.currentText())
        pickets = {int(table.item(index.row(), 0).text()) for index in rows}
        tasks = [(p, reference_srcpts, rmsre_threshold) for p in self.model.points
                 if p.pr == pr and p.pk in pickets]
        if not tasks or not self._backend_available(self.backend, (task[0] for task in tasks)):
            return

        num_processes = min(max(1, (os.cpu_count() or 1) - 1), len(tasks), self.MAX_PROCESS_LIMIT)
        logging.info(f'Запуск {num_processes} процессов для обработки {len(tasks)} точек')
        self.view.progress_bar_initial_settings(0, len(tasks))
        with Pool(processes=num_processes) as pool:
            for res in pool.imap_unordered(auto_fitting_srcpts_worker, tasks):
                ind = self.model.get_index(res.pr, res.pk)
                self.model.points[ind] = res
                self.view.progress_bar_iteration()
        self.view.progressBar.setValue(0)
        self.update_table_picket()
        if self.model.current_index != -1:
            self.view.fill_srcpts_menu(self.model.current_point().src_pts)
            self.curves_plot()
        self.pseudo_curves_plot()

    def turn_off_dialog(self):
        if self.model.points is None:
            return
        current_value = self.model.current_point().turn_off
        value, ok_pressed = QInputDialog.getDouble(None, 'turn off', 'Input turn off value in ms:',
                                                   value=current_value, minValue=0.01, maxValue=10,
                                                   decimals=2, step=0.01)
        if not ok_pressed:
            return
        self.set_turn_off(value)
        self.view.fill_turn_off_menu(value)
        print('Completed')

    def colormap_dialog(self):
        if self.model.points is None:
            return
        value, ok_pressed = QInputDialog.getText(None, 'Colormap', 'Input colormap name in cm:',
                                                 text=self.view.cross_section_color_palette)
        if not ok_pressed:
            return
        try:
            from matplotlib import colormaps
            colormaps.get_cmap(value)
            print(f'Палитра \'{value}\' существует')
            self.view.cross_section_color_palette = value
            self.cross_section_plot()
            self.pseudo_curves_plot()
        except ValueError:
            QMessageBox.information(None, 'Info', f'{value} palette not found')


    def on_map_vertical_slider_moved(self):
        self.view.lblCurrentDepth.setText(f'{self.view.verticalSliderMap.value()}')
        self.map_plot()

    def tab_widget_page_change(self):
        if self.view.tab_widget.currentIndex() == 1:
            self.map_plot()
        elif self.view.tab_widget.currentWidget() is self.view.tabPseudoSection:
            self.pseudo_curves_plot()

    def pseudo_curves_plot(self):
        view = self.view
        if view.tab_widget.currentWidget() is not view.tabPseudoSection:
            return
        profile = view.get_selected_profile()
        if profile:
            data = self.model.get_data_for_pseudo_section(
                int(profile), reversed_profile=view.cross_section_reversed)
        else:
            data = np.empty(0), np.empty(0), np.empty((0, 0)), np.empty((0, 0))
        view.time_pseudo_section.set_data(
            *data, palette=view.cross_section_color_palette, log_y=view.curves_plot_log_y)

    def checkbox_table_picket_advance_column_view_check(self):
        self.view.table_picket_hidden_column()

    def checkbox_curves_plot_log_y_check(self):
        """
        Лог или симлог по оси Y на графиках
        :return:
        """
        self.view.curves_plot_log_y = self.view.check_box_curves_plot_log_y.isChecked()
        self.curves_plot()
        self.pseudo_curves_plot()
