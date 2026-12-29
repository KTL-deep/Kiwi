"""Native controls testing using only synthetic data and no capture/playback."""
import os
import unittest
from pathlib import Path
from unittest.mock import patch
import test_ui_timeline as timeline
main=timeline.main


def key(widget, code, mods=main.Qt.NoModifier):
    for event_type in (main.QEvent.KeyPress,main.QEvent.KeyRelease):
        main.QApplication.sendEvent(widget,main.QKeyEvent(event_type,code,mods))
    main.QApplication.processEvents()


def mouse(widget,event,pos,button,buttons):
    global_pos=main.QPointF(widget.mapToGlobal(pos.toPoint()))
    main.QApplication.sendEvent(widget,main.QMouseEvent(event,pos,global_pos,button,buttons,main.Qt.NoModifier))
    main.QApplication.processEvents()


def snapshot(widget, name, popup=None):
    target=os.environ.get("KIWI_CONTROLS_CAPTURE")
    if not target:
        return
    pix=widget.grab()
    if popup is not None:
        # Compose two actual Qt widget grabs (not desktop pixels or a mockup).
        pos=widget.mapFromGlobal(popup.mapToGlobal(main.QPoint()))
        overlay=popup.grab()
        scale=pix.devicePixelRatio()
        bounds=main.QRect(main.QPoint(),widget.size()).united(main.QRect(pos,popup.size()))
        composite=main.QPixmap(round(bounds.width()*scale),round(bounds.height()*scale))
        composite.setDevicePixelRatio(scale)
        composite.fill(main.Qt.transparent)
        p=main.QPainter(composite)
        offset=-bounds.topLeft()
        p.drawPixmap(offset,pix)
        p.drawPixmap(pos+offset,overlay)
        p.end()
        pix=composite
    Path(target).mkdir(exist_ok=True,parents=True)
    pix.save(str(Path(target)/name))


class ControlUI(unittest.TestCase):
    setUpClass=classmethod(timeline.TimelineUI.setUpClass.__func__)
    setUp=timeline.TimelineUI.setUp
    tearDown=timeline.TimelineUI.tearDown
    check_inside=timeline.TimelineUI.check_inside
    def open_popup(self, combo):
        self.assertTrue(combo.isVisible())
        popup=combo.view().window()
        popup.setAttribute(main.Qt.WA_DontShowOnScreen,True)
        combo.showPopup()
        self.app.processEvents()
        self.assertTrue(combo.view().isVisible())
        self.assertGreater(combo.view().viewport().height(),12)
        return popup

    def choose(self,combo,index):
        self.open_popup(combo)
        view=combo.view()
        model_index=combo.model().index(index,combo.modelColumn())
        view.scrollTo(model_index)
        self.app.processEvents()
        rect=view.visualRect(model_index)
        self.assertFalse(rect.isEmpty())
        pos=main.QPointF(rect.center())
        for event,buttons in ((main.QEvent.MouseButtonPress,main.Qt.LeftButton),
                              (main.QEvent.MouseButtonRelease,main.Qt.NoButton)):
            mouse(view.viewport(),event,pos,main.Qt.LeftButton,buttons)
        # Qt itself must close the popup and commit the selected item.
        self.assertEqual(combo.currentIndex(),index)
        self.assertFalse(view.isVisible())

    def test_player_and_summary_controls(self):
        self.w.resize(1100,720)
        self.w.rec=None
        self.w.data["pending"]=False
        (self.case/"play.wav").write_bytes(b"not an audio device")
        self.w.player.pos=968
        self.w.render()
        self.app.processEvents()
        self.check_inside(self.w.slider,self.w)
        self.check_inside(self.w.rate,self.w)
        snapshot(self.w,"Kiwi-player-light.png")
        popup=self.open_popup(self.w.rate)
        snapshot(self.w,"Kiwi-player-light-popup.png",popup)
        self.w.rate.hidePopup()
        self.choose(self.w.rate,2)
        self.assertEqual(self.w.player.speed,1.5)
        self.w.rate.setFocus(); key(self.w.rate,main.Qt.Key_Down)
        self.assertEqual(self.w.rate.currentIndex(),3)
        self.assertEqual(self.w.player.speed,2)
        with patch.object(self.w,"seek") as seek:
            self.w.slider.setFocus()
            self.w.slider.setValue(100)
            key(self.w.slider,main.Qt.Key_Right)
            self.assertEqual(self.w.slider.value(),101)
            seek.assert_called_once_with(101)
            seek.reset_mock()
            self.w.slider.setSliderDown(True)
            self.w.slider.setSliderPosition(321)
            self.w.slider.setSliderDown(False)
            seek.assert_called_once_with(321)
            seek.reset_mock()
            slider=self.w.slider
            opt=main.QStyleOptionSlider()
            slider.initStyleOption(opt)
            handle=slider.style().subControlRect(main.QStyle.CC_Slider,opt,main.QStyle.SC_SliderHandle,slider)
            start=main.QPointF(handle.center()); end=main.QPointF(start.x()+40,start.y())
            mouse(slider,main.QEvent.MouseButtonPress,start,main.Qt.LeftButton,main.Qt.LeftButton)
            mouse(slider,main.QEvent.MouseMove,end,main.Qt.NoButton,main.Qt.LeftButton)
            mouse(slider,main.QEvent.MouseButtonRelease,end,main.Qt.LeftButton,main.Qt.NoButton)
            self.assertGreater(slider.value(),321)
            seek.assert_called_once_with(slider.value())
            seek.reset_mock()
            slider.setValue(111)
            seek.assert_not_called() # playback updates should not seek
            slider.setEnabled(False)
            key(slider,main.Qt.Key_Right)
            self.assertEqual(slider.value(),111)
            seek.assert_not_called()
            slider.setEnabled(True)
        self.w.tabs.setCurrentIndex(1)
        self.w.render(); self.app.processEvents()
        self.choose(self.w.kind,1)
        self.w.kind.setFocus(); key(self.w.kind,main.Qt.Key_Home)
        self.assertEqual(self.w.kind.currentIndex(),0)
        popup=self.open_popup(self.w.kind)
        snapshot(self.w,"Kiwi-summary-light-popup.png",popup)
        self.w.kind.hidePopup()
        self.w.conf["theme"]=2
        self.w.theme(); self.w.render(); self.app.processEvents()
        self.w.tabs.setCurrentIndex(0)
        self.w.render(); self.app.processEvents()
        snapshot(self.w,"Kiwi-player-dark.png")
        popup=self.open_popup(self.w.rate)
        snapshot(self.w,"Kiwi-player-dark-popup.png",popup)
        self.w.rate.hidePopup()
        for width in (720,650):
            self.w.resize(width,720); self.app.processEvents()
            self.check_inside(self.w.slider,self.w)
            self.check_inside(self.w.rate,self.w)
            self.assertGreater(self.w.slider.width(),80)
            self.choose(self.w.rate,1)
            self.assertEqual(self.w.player.speed,1.25)
        self.w.conf["color"]="#171918"
        self.w.theme()
        self.assertIn("background:#f4f4ef",self.w.styleSheet())

    def inspect_dialog(self,d):
        d.setAttribute(main.Qt.WA_DontShowOnScreen,True)
        available=d.screen().availableGeometry()
        d.resize(min(510,available.width()-20),min(500,available.height()-40))
        d.show(); self.app.processEvents()
        combos=d.findChildren(main.QComboBox)
        for combo in combos:
            if combo.count()>1:
                self.choose(combo,combo.count()-1)
                key(combo,main.Qt.Key_Home)
                self.assertEqual(combo.currentIndex(),0)
        for spin in d.findChildren(main.QSpinBox):
            v=spin.value()
            key(spin,main.Qt.Key_Up)
            self.assertEqual(spin.value(),min(v+spin.singleStep(),spin.maximum()))
            key(spin,main.Qt.Key_Down)
            self.assertEqual(spin.value(),v)
            opt=main.QStyleOptionSpinBox(); spin.initStyleOption(opt)
            for ctrl,delta in ((main.QStyle.SC_SpinBoxUp,1),(main.QStyle.SC_SpinBoxDown,0)):
                rect=spin.style().subControlRect(main.QStyle.CC_SpinBox,opt,ctrl,spin)
                self.assertGreaterEqual(rect.width(),12)
                self.assertGreaterEqual(rect.height(),9)
                for event,buttons in ((main.QEvent.MouseButtonPress,main.Qt.LeftButton),
                                      (main.QEvent.MouseButtonRelease,main.Qt.NoButton)):
                    mouse(spin,event,main.QPointF(rect.center()),main.Qt.LeftButton,buttons)
                self.assertEqual(spin.value(),v+delta)
        return combos

    def test_settings_and_source_controls(self):
        for theme,name in ((1,"light"),(2,"dark")):
            self.w.conf["theme"]=theme
            self.w.theme()
            def reject(d,l,text):
                combos=self.inspect_dialog(d)
                self.assertGreaterEqual(len(combos),2)
                popup=self.open_popup(combos[0])
                snapshot(d,f"Kiwi-settings-{name}-popup.png",popup)
                combos[0].hidePopup()
                d.hide()
                return False
            with patch.object(main,"accept",side_effect=reject):
                self.w.settings()
        def reject_source(d,l,text):
            combos=self.inspect_dialog(d)
            self.assertGreaterEqual(len(combos),2)
            popup=self.open_popup(combos[0])
            snapshot(d,"Kiwi-source-dark-popup.png",popup)
            combos[0].hidePopup(); d.hide()
            return False
        with patch.object(main,"windows",return_value=[(1234,"mstsc.exe","Synthetic RDP"),(2345,"call.exe","Synthetic call")]), \
             patch("sounddevice.query_devices",return_value=[dict(name="Synthetic mic",max_input_channels=1,hostapi=0)]), \
             patch("sounddevice.query_hostapis",return_value=dict(name="Synthetic host")), \
             patch.object(main,"accept",side_effect=reject_source), patch.object(main,"Recorder") as recorder:
            self.w.new(); recorder.assert_not_called()


if __name__=="__main__":
    unittest.main(verbosity=2)
