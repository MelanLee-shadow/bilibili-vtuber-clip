"""Bounded deterministic policy probes; no model or audio acquisition."""
from __future__ import annotations

from dataclasses import replace
import time


from src.autoslice.finding_closure_ports import RetainedObject
from src.autoslice.finding_closure_shell import ProviderController, RateFeedback, Route


def route(model, modality='text', provider='recorded', key='account-a'):
    return Route(provider,modality,RetainedObject.from_value({
        'transport':'recorded','models':[model],'effort':'medium'}),key)


def test_adaptive_provider_windows_do_not_mix_audio_and_text_or_cap_growth():
    now=[10.0]
    controller=ProviderController(clock=lambda:now[0])
    audio,text=route('audio','audio'),route('text')
    controller.acquire(audio)
    controller.acquire(text)
    controller.finish(audio,RateFeedback(True,7))
    controller.finish(text,RateFeedback())
    assert controller.windows[('recorded','audio')].limit==10
    assert controller.windows[('recorded','audio')].retry_at==17
    assert controller.windows[('recorded','text')].limit==21
    controller.acquire(text)
    controller.finish(text,RateFeedback(successful=False))
    assert controller.windows[('recorded','text')].limit==21
    now[0]=17.0
    controller.acquire(audio)
    controller.finish(audio,RateFeedback())
    for _ in range(25):
        controller.acquire(text);controller.finish(text,RateFeedback())
    assert controller.windows[('recorded','text')].limit>40
