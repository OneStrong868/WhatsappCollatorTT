package com.antigravity.whatsappcollator

import android.app.Application
import com.antigravity.whatsappcollator.data.AppRepository

class CollatorApp : Application() {
    lateinit var repository: AppRepository
        private set

    override fun onCreate() {
        super.onCreate()
        repository = AppRepository(this)
    }
}
