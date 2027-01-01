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


"""Exercise settings and real worker processes without touching user data."""
from contextlib import chdir
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import Mock, patch

import numpy as np

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog

from src.calculations import native_cpu
from src.controller import MainController
from src.models import SurveyData

ROOT = Path(__file__).resolve().parents[2]


class BackendGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(chdir(folder))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop('INVERSEEMPY1D_BACKEND', None)
        self.enterContext(patch('logging.basicConfig'))
        self.enterContext(patch('src.controller.QSettings', side_effect=lambda *_: QSettings(
            str(Path(folder) / 'settings.ini'), QSettings.Format.IniFormat)))
        self.copy = Path(shutil.copy(ROOT / 'example/synthetic_2profiles_noise_5_vci.emp', folder))

    def controller(self):
        controller = MainController('test')
        controller.view.show_error = Mock()
        controller.view.open_file_dialog = Mock(return_value=str(self.copy))
        self.addCleanup(self.close, controller)
        return controller

    def close(self, controller):
        controller._shutdown()
        self.app.processEvents()
        controller.view.close()
        controller.view.deleteLater()
        controller.deleteLater()
        self.app.processEvents()

    def wait(self, controller):
        deadline = monotonic() + 60
        while controller._calculation_worker is not None:
            self.assertLess(monotonic(), deadline)
            QTest.qWait(20)
        self.assertTrue(controller.view.menuBar().isEnabled())
        controller.view.show_error.assert_not_called()

    def test_process_limit(self):
        with patch('src.controller.os.cpu_count', return_value=8):
            c = self.controller()
        action = c.view.actionMaxProcesses
        self.assertIn(action, c.view.menuOptions.actions())
        self.assertIn('(8)', action.text())
        limits = []

        def choose_one():
            dialog = self.app.activeModalWidget()
            limits.append((dialog.intMinimum(), dialog.intMaximum(), dialog.intValue()))
            dialog.setIntValue(1)
            dialog.accept()

        QTimer.singleShot(0, choose_one)
        action.trigger()
        self.assertEqual(limits, [(1, 8, 8)])
        self.assertIn('(1)', action.text())
        with patch.object(QInputDialog, 'getInt', return_value=(4, False)):
            action.trigger()
        self.assertEqual(c.MAX_PROCESS_LIMIT, 1)

        reopened = self.controller()
        self.assertIn('(1)', reopened.view.actionMaxProcesses.text())
        reopened.load_data()
        reopened.view.spinBoxMaxIteration.setValue(1)
        keys = [(p.pr, p.pk) for p in reopened.model.points[:2]]
        for backend, kind in (('empymod', 'direct'), ('native', 'inverse')):
            with self.subTest(backend=backend, kind=kind):
                reopened.view.backend_actions[backend].trigger()
                reopened._calculate_selection(kind, keys)
                self.wait(reopened)
                self.assertEqual(reopened._processes, 1)
                self.assertIn('2/2 pickets', reopened.view.statusbar.currentMessage())

    def test_saved_process_limit_respects_cpu_count(self):
        c = self.controller()
        c.settings.setValue('calculation/max_processes', 32)
        with patch('src.controller.os.cpu_count', return_value=4):
            self.assertEqual(self.controller().MAX_PROCESS_LIMIT, 4)
        c.settings.setValue('calculation/max_processes', 'invalid')
        with patch('src.controller.os.cpu_count', return_value=64):
            self.assertEqual(self.controller().MAX_PROCESS_LIMIT, 30)

    def test_persistence_and_unavailable_library(self):
        with patch.object(native_cpu, 'library', side_effect=RuntimeError('Missing library')) as load:
            c = self.controller()
            self.assertTrue(c.view.backend_actions['empymod'].isChecked())
            load.assert_not_called()
            c.view.backend_actions['native'].trigger()
            c.view.show_error.assert_called_once_with('Missing library')
            self.assertTrue(c.view.backend_actions['empymod'].isChecked())
            self.assertIsNone(c.settings.value('calculation/backend'))
        with patch.object(native_cpu, 'library', return_value=(None, 4)):
            c.view.backend_actions['native'].trigger()
        reopened = self.controller()
        self.assertTrue(reopened.view.backend_actions['native'].isChecked())
        reopened.load_data()
        reopened.view.show_error.assert_not_called()
        for p in reopened.model.points:
            self.assertEqual(p.backend, 'native')
            self.assertEqual([p.hankel_func_arg, p.fourier_func_arg], reopened.dlf_filters)
        p.loop_height = -1.
        with patch.object(native_cpu, 'library', return_value=(None, 4)):
            reopened._start_calculation([p], 'direct')
        self.assertIsNone(reopened._calculation_worker)
        self.assertIn('loop height', reopened.view.show_error.call_args.args[0])
        reopened.view.backend_actions['empymod'].trigger()
        self.assertTrue(all(p.backend == 'empymod' for p in reopened.model.points))
        self.assertEqual(self.controller().backend, 'empymod')

    def test_ordinary_inversion_keeps_table_and_emp_in_metres(self):
        self.copy = Path(shutil.copy(ROOT / 'example/synthetic_2profiles_noise_5.emp', '.'))
        c = self.controller()
        c.load_data()
        c.view.backend_actions['native'].trigger()
        c.view.spinBoxMaxIteration.setValue(3)
        c.view.tablePickets.setCurrentCell(0, 0)
        p = c.model.current_point()
        self.assertFalse(p.vci)
        bounds = np.array(p.get_param_borders_thickness())
        c.view.btnInverseProblem.click()
        self.wait(c)
        self.assertGreater(c._iterations, 0)
        h = p.get_param_thickness()
        self.assertTrue(np.all(h >= bounds[:, 0] - 1e-6))
        self.assertTrue(np.all(h <= bounds[:, 1] + 1e-6))
        _, shown = c.view.get_model_into_table()
        np.testing.assert_allclose(shown, h, atol=.00501)
        c.model.save_data(self.copy)
        saved = SurveyData()
        saved.load_data(self.copy)
        restored = saved.get_point(p.pr, p.pk)
        np.testing.assert_allclose(restored.get_param_thickness(), shown)
        np.testing.assert_array_equal(restored.get_param_borders_thickness(), bounds)

    def test_direct_stop_restart_preview_and_autosave(self):
        c = self.controller()
        c.load_data()
        c.view.backend_actions['native'].trigger()
        c.view.show_error.assert_not_called()
        c.view.spinBoxMaxIteration.setValue(3)
        c.view.tablePickets.setCurrentCell(0, 0)
        p = c.model.current_point()
        c.view.edLoopArea.setText('127.5')
        c.view.btnLoopAreaApply.click()
        self.assertEqual(p.loop_area, 127.5)
        h = p.get_param_thickness().copy()
        original = self.copy.read_bytes()
        c.view.btnDirectProblem.click()
        self.wait(c)
        np.testing.assert_array_equal(np.loadtxt('theoretical_curve.txt'), p.theory_curve)
        c.view.btnInverseProblem.click()
        self.assertFalse(c.view.menuBar().isEnabled())
        c.view.btnInverseProblem.click()
        self.wait(c)
        self.assertIn('Stopped', c.view.statusbar.currentMessage())
        c.view.btnInverseProblem.click()
        self.wait(c)
        self.assertGreater(c._iterations, 0)
        np.testing.assert_array_equal(p.get_param_thickness(), h)
        self.assertEqual(original, self.copy.read_bytes())
        c._calculate_selection('inverse', [(q.pr, q.pk) for q in c.model.points[:2]])
        self.wait(c)
        self.assertNotEqual(original, self.copy.read_bytes())
        saved = SurveyData()
        saved.load_data(self.copy)
        self.assertEqual(len(saved.points), len(c.model.points))
        self.assertTrue(saved.points[0].vci)
        self.assertNotIn('backend', saved.create_json_project_settings())
